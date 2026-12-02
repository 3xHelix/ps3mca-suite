# DEVLOG - engineering state (2026-12-01)

Supersedes the June log, which wrongly listed missing keys as the blocker;
authentication already worked. The real faults were in the filesystem layer.

## Rewritten
- `ps2fs_core.c`: the old one had FREE/END swapped, no indirect FAT level, no
  `alloc_offset`, and its test image shared those bugs. Now a RAM cache with
  per-cluster ordered flush.
- `ecc.c`: real Hamming code; matches every page of a real card.
- `ps3mca_backend.c`: erase (0x21/0x82/0x12), journalled + verified block
  writes, session recovery tied to CardIV+CardMaterial. Never log those
  derived keys.
- `ps2fs_ops.c`, `main.c`: FUSE must stay single-threaded (`-s`); fork happens
  before libusb is opened; daemon drops stdio and logs to syslog.

## Facts about the hardware (official 8 MB card)
- 16384 pages, flags 0x2b, alloc_offset 49, alloc_end 8127, ifc 16, backup
  blocks 1023/1022. It is a FreeMcBoot card.
- alloc_end is relative to alloc_offset; the console allocates only
  `N/1000*1000+1` clusters. Directory times are JST.
- 0xF3 (auth reset) drops the session: useful for fault injection.

## Verified
- Images 8-128 MB through FUSE, with independent `fsck.py`.
- ASan/UBSan model stress (thousands of ops); 240 simulated power cuts, no
  structural errors (cross-directory moves and replaces excluded: known window).
- Hardware: read of all 44 files, write, append, rename, move, replace,
  truncate, mtime, ENOSPC, delete, staged journal replay; 8 read and 12 write
  session drops recovered; different card ID refused. Card restored after.

## Removal detection (adaptor 054c:02ea)
- Command `AA 40` answers `55 tt`: 00 none, 02 PS2 (01 PS1 per other drivers).
- Interrupt IN 0x83 sends one byte per change: 02 removed, 03 inserted. Found
  by experiment on one adaptor. Silent at startup; stale events were seen once,
  so the queue is drained at open and `AA 40` gives the initial state.
- A watcher thread latches `removed` on any event; `block_erase` is the gate
  for all writes and also asks `AA 40`. The first version gated too late and
  touched the journal of a removed card: keep the check before any command.
- After the latch every operation returns ENODEV, cached data included. Only
  getattr("/") succeeds, so the folder does not seem to vanish.
- Verified: no false alarms (writes, forced drops, 2000 status checks, full
  dumps); no card command sent after a simulated latch; two live pulls detected
  (one known to be a read-only mount): access blocked and the pop-up seen.
- Verified live 2026-12-01: after a pull and reinsertion the same process kept
  refusing access, with the folder visible; on unmount the adaptor reported the
  card present (02) with a queued 03 event.

## ps2mc-tool / Studio, hardware run 2026-12-01
- Old-driver and tool backups byte-identical; 23 refusals (no, wrong, altered ID,
  missing or impossible pre-backup) left the card byte-identical.
- Import, export, overwrite, copy both ways, rm, then restore (8 blocks): all 44
  files identical; only journal scratch block 1023 differs.
- `watch` exits with its parent, so it cannot hold the adaptor.
- Icon animation speed and light direction are unconfirmed against a console.

## Open
- A real pull during a write has not been tried.
- One full dump failed on 2026-12-01 straight after a raw restore; stderr was
  discarded, so the cause is unknown. A dropped session fits (the retry had to
  log in again) and is now recovered, but the original was not reproduced.
- No fsck repair, bad-block remap or PSU import. Not yet tried in a console.

## Running the C tests
    gcc -g -fsanitize=address,undefined -std=gnu11 -D_GNU_SOURCE \
        test/stress.c src/ps2fs_core.c src/superblock.c -o /tmp/stress
    /tmp/stress /tmp/s.vmc SEED OPS [CUT] && python3 test/fsck.py /tmp/s.vmc
    gcc -g -fsanitize=address,undefined -std=gnu11 -D_GNU_SOURCE test/unit.c \
        src/ps2fs_core.c src/superblock.c src/ecc.c src/file_backend.c -o /tmp/unit
    /tmp/unit /tmp/u.vmc

## Damaged cards, 2026-12-01

A second card (id B) has a damaged superblock and FAT: pages 0-67 match what the original driver's
`format` writes (no erase first, wrong ECC). Raw dump: backups/card2-damaged-raw.ps2 (do not restore).
Nothing was written to it.

- `info` reports `fault` ("", "unformatted", "superblock", "filesystem") instead of failing on ECC errors, so the card
  can be identified; `check` locates damage without a superblock.
- `format --rebuild`: block 0 blanked first and written last. Power cut at every flash operation in simulation.
  Found this way: a superblock torn inside page 0 (no ECC yet) was taken for healthy.
- Not yet run on hardware.

## PS1 support, 2026-12-01
Added after measuring the adaptor with an official Sony card; see docs/PS1_SUPPORT.md for every measurement.

## MemCard PRO2, 2026-12-01
Protocol read from memcard.pro's own page: JSON over a WebSocket relay, {"type":"relay","data":{id,method,path,body}},
peer check, then /api/*. Verified live with reads only (deviceInfo, version, currentState, settings, query); writes only
against a fake relay. system/info and wifi/status give 404 on 1.6.0. Settings are written whole, so the client reads,
changes one value, writes and reads back. The page's names defaultCardSizePS2 and extraDriveStrengthPS1 differ from what
the card reports (defaultSizePS2, extraDrivePS1); only reported names are sent.
As a card in the adaptor (measured the same day): retail-key login only, key slots ignored, constant nonce, readable without login,
6.2 ms per page, no erased pages, so the developer-key login used for Sony cards fails and it has no card ID there.

## Card kinds, 2026-12-01
Login fallback, MMCE ping, 32-page read support, read-only classes; docs/CARD_KINDS.md, test/card_kinds_test.py,
gui/tests/test_kinds.py. Found by test: the Find dialog could accept a device that was never clicked.

Scratch files live in .tmp/ (safe to delete when nothing is running).

## FreeMcBoot installed on a real card, 2026-12-01
Sony card B: 4 signatures compared equal (32/32) to the ones a real installation had left on the same card, then
the 1.966 package was installed with gui/ps2mc/fmcb.py + `sign` + `import` (9.5 min including backup). 37 files verified by
export, both checkers and an independent reader. Booted on an SCPH-77001 the same evening: FreeMcBoot starts and all seven folders show.

## MemCard PRO2 SD card view, blank-card warning, no polling, 2026-12-01
gui/ps2mc/sdcard.py, ui/sd_ui.py, tests/test_sd.py. Found by test: the watcher stayed off after a PRO2 was taken out, because
that was decided before "no card" was recorded. Not yet used on a real SD card for writing.

## Release packaging, 2026-12-01
packaging/build.sh: static ps2mc-tool/ps2mc-fuse (Alpine, musl, no network), AppImage with Python 3.12 + Qt 6.11.2, source
tarball, SHA256SUMS; downloads pinned. Found while doing it: musl cannot replace stderr (driver now pipes fd 2 to syslog
there); AppRun leaked PYTHONHOME/LD_LIBRARY_PATH into programs the window starts; on Qt 6.8 Settings > Save crashed
(QListView.update) and a refused redirect ended as a plain 3xx answer. All app suites pass on the bundled runtime; the
static driver passed a write/remount/fsck round. Not yet run on a desktop session or with the adaptor from the AppImage.

## Speed test, 2026-12-01
ps2mc-tool speed (timing per sub-command in the backend, ps3mca_put_raw_block, ps2fs_free_block); Tools > Speed Test.
Result: the link to the card is the limit (docs/CARD_KINDS.md). Not built: bigger pieces than 128 bytes (untested by anyone,
at most ~8%).

## Blind writes, file-checked backups, 2026-12-01
--no-readback (Settings > Cards > Checking writes): no read-back per block or PS1 sector and no final pass; the check that the
card still holds what was last read stays. Results then say "verified": false. Backups are verified by re-reading the file
from the disk (fsync, page cache dropped) against the hash of what was read; --verify-card (Settings) reads the card twice
as before. Old hardware tests keep --verify-card: their pull and cancel points are counted in card reads.

## Copying between card files of the SD card, 2026-12-01
SD view: several cards can be chosen and opened together; two of the same kind open side by side in the Transfer view.
Operations now name the devices they change (Operation.written): a copy backs up only its destination, a move both.

## PS2 settings editor, 2026-12-01
ps2mc-tool put (one file, temporary name, compared, renamed over; --expect-sha), gui/ps2mc/ps2conf.py (byte-exact
key=value model, IPCONFIG.DAT, a clone of FreeMcBoot 1.966's CNF reader), ps2schemas.py (per-file fields, OPL build
detection), ui/ps2settings_ui.py. Research: docs/PS2_SETTINGS.md. Checked on a scratch copy of the FreeMcBoot card's
backup: all five files round-trip exactly, OPL recognised as the bdm3 build, a real put kept the card consistent.
Not yet used on a real card in the adaptor.

## Windows 11 x64, 2026-12-02
Helper: MinGW-w64, src/compat_win.[ch]. Found by test/win_diff.py under Wine: text mode altered CR LF in files the
helper read and wrote (a backup's own verify caught it on the real card); open() now always adds O_BINARY; partial
outputs are closed before deletion. App: gui/ps2mc/plat.py; cancelling writes "q" to the helper's stdin; mounting is
off on Windows. A real card read in a Windows 11 VM (USB redirected) gave a backup identical to the Linux one;
reading there is ~5x slower (USB redirection).

## FreeMcBoot for the MemCard PRO2: prebuilt images, 2026-12-02
Tools > FreeMcBoot > MemCard PRO2: the five images of israpps/FreeMcBoot-Installer release mcpro2-img, pinned by
SHA-256 (the release publishes none); the 1.966 image's signed files equal those of the user's booting PRO2 card.
Written with Restore in whole-card mode (restore --whole: the images use the console's layout, ifc 16 / alloc 49,
while create makes ifc 8 / alloc 41), or added to a PRO2 SD card as a new card folder. Sony cards are refused as
targets: their boot files must be signed by the card. Also: create on Windows read the new file's size by name,
which Windows only updates on close; the size now comes from the open file.

## FreeMcBoot window: three pinned downloads, 2026-12-02
USB Installer (release latest, FMCB-1953…1966.7z), prebuilt memory card for the MemCard PRO2 (mcpro2-img) and the
Apps package (APPS), each pinned by SHA-256 (no release publishes any); FMCB-1966.7z equals the package that installed
the working card. Downloads unpack with 7-Zip when it is installed; Install uses the unpacked installer. The GitHub
release listing (API) is gone.

## Rename to ps3mca, 2026-12-02
ps2mc-tool -> ps3mca-cli, ps2mc-fuse -> ps3mca-fuse, gui/ps2mc -> gui/ps3mca, desktop/ps2card -> desktop/ps3mca-card,
PS2MC_* -> PS3MCA_*, fsname ps2mc -> ps3mca, app folders ps2mc-studio -> ps3mca-suite (copied over on first start),
keys ~/.config/ps3mca/ps3mca.ini (the old ~/.config/ps2mc-fuse and ~/ps3mca.ini are still read). Old driver and
helper processes and old mounts are still recognised. The three hash labels inside card IDs keep "ps2mc": changing
them would change every card's ID (the bulk rename did, and the tests caught it).

## Writing to third-party cards, also those that erase 32 pages, 2026-12-02
Third-party cards that log in are now written; read-only remains for unidentified cards and for a filesystem laid out
in blocks of another size than the card erases (ps2fs_layout_writable). The program keeps 16-page blocks; the adaptor
code maps them to the card's erase blocks (erase addressed by erase block, other half read and written back, journal
in 32-page units as the console's), and write_eblock writes both halves at once. Images with 32-page layouts are
written too; format --rebuild keeps an image's layout. The simulated adaptor now erases 32 pages with FAKE_PPB=32,
so a write that would wipe the other half is caught ("page programmed twice").
Found by the simulated power cuts: on this layout block 0 also holds the allocation table's first clusters, and a cut
while it was being erased left a card without a superblock (a console would call it unformatted). The superblock is
now taken from the journal's finished copy of block 0, and the write completed. Also, for all cards: journal marks
that cannot be read (a cut while the journal was erased) made the card refuse every write until formatted; they are
now discarded, as they never stand for a write in progress. Marks that read well but disagree are still refused.
On the user's 128 MB card (backed up first): import of a 78 KB save verified and
exported equal, neighbours unchanged, deleted again with the free space exactly as before; a 7.7 MB save 788 s
journalled, 213 s with --fast (the app now uses --fast for imports to 32-page cards). The write speed test is refused
on these cards. test/card_kinds_test.py: power cut at every flash operation of a delete and through an import.

## Faster writes to large cards, 2026-12-02
Measured with the simulated adaptor on a copy of the 128 MB card (FAKE_RLOG lists every page read and programmed):
importing a 78 KB save read 4807 pages, 2032 of them two whole passes over the 512 KB allocation table (free space
counted before writing, then again after mounting for writing). Now: free space is checked only until enough is found
(ps2fs_has_free, also in create/grow); the read-only mount's cache is kept for the write mount when the journal was
clean (ps2fs_unmount_keep, not for emulated cards); blocks that nothing on the card uses are not read before they are
filled (BLANK, exempt from the "card changed" check); a cluster the card's table has as free is written in the first
pass of a sync (due()), so a new folder is on the card before its entry and ps2fs_mkdir_room needs no sync of its own;
folders are created big enough for the save (no growth, one sync each, per file); and on the adaptor with read-back
on, the check after writing uses what was read back rather than reading the save twice more (--verify-card keeps the
old way). 78 KB save: 4807 -> 1095 reads, 14 -> 10 journalled writes. On the real card: 34.6 s -> 9.0 s; 7.7 MB with
--fast 397 s -> 194 s; exports identical, check clean afterwards.
How the PS2 does it (ps2sdk mcman): 36 cached clusters, a flush rewrites the whole erase block (reading missing pages),
journals only blocks with table/folder clusters, file data is rewritten in place unjournalled; free space rescanned
from a hint each time; one page per SIO2 transaction. Nothing there to copy beyond what is above.
Reads: Sony's PS3 library uses AA 52 (one-request page read); this adaptor answers 55 a4. Bigger 0x43 chunks work
(176 and 255 bytes, data identical) but save only 9%: not used.
