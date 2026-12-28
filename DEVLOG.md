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

## MemCard PRO2 as the adaptor itself, 2026-12-02
Plugged into the PC by USB, a PRO2 in its adaptor mode enumerates as 054c:02ea (USB 1.1, same endpoints, no strings).
In the state seen, AA 40 answered 55 AF (not 0/1/2) every time, and no AA 42 card command got any reply. 0xAF was taken
for a PS2 card, so the app ran info, whose login retries waited 5 s per unanswered request for minutes; SIGTERM was only
noted, not acted on, while opening. Now: AF (any type above 2) is PS3MCA_NOT_READY, open fails at once with code
not_ready and watch reports {"present":false,"type":3}, shown in the app as "No card ready" and never read; after two
requests in a row with no reply at all, further requests fail at once until AA 40 answers again (also not_ready); and
a stop request cancels requests while the card is being opened (ps3mca_cancel). Simulated: FAKE_STATE=notready|mute.
Later the same evening, FMCB card loaded on the PRO2 and read through it (read-only throughout):
- 55 AF is not "no card": the PRO2's card-command path is jammed. A card command it does not know (our 8b MMCE ping,
  and 81 23, the page-read start) is left unanswered; from then on no AA 42 command is answered and AA 40 says 55 AF,
  however long one waits. One AA 52 page read (Sony's PS3 library's request, 9 bytes, 03 <page LE32> 55 2B) is
  answered and puts it right. It was probably jammed from the app's first attempt or from being plugged in.
- After a wake: login with the retail keys in slot 1, validate, termination code, GetSpecs all work. GetSpecs says 64
  pages for the 8 MB card (megabits?, valid EDC). AA 52 answers in ~3 ms: 55 5A 10 02, 512 data bytes, then only 14
  of the 16 spare bytes: spare bytes 10 and 11 are missing (the 10 sent equal the ECC computed from the data).
- Now: wake() sends that read on 55 AF (before opening, and in watch) and after an unanswered MMCE ping (1 s wait);
  a device that wakes so is an emulator acting as the adaptor (mc->bridge; maker mmce, mmce "bridge", volatile,
  read-only: writing by AA 57 has not been tried). Its pages are read by AA 52, spare bytes 10-11 filled in from the
  data (all ff on an erased page); its size comes from the superblock, else GetSpecs x 256.
- Result: info in 2.5 s; backup of the FMCB card 61 s (the Sony adaptor: 99 s for the same size), no ECC errors,
  check of the image clean (41 files, journal clean). Simulated: FAKE_STATE=pro2.

- The app draws it as the PRO2 with its Manage screen (mmce "bridge" counts as a PRO2), also while no card is ready:
  only a PRO2 answers AA 40 with 55 AF, and the "No card ready" page then offers Manage.

## Two adaptors at once, 2026-12-04
For a Sony adaptor and a PRO2 acting as one side by side; both enumerate as 054c:02ea with no serial number and the
same bcdDevice, so an adaptor is named by its USB port ("BUS-PORT.PORT...", e.g. 3-1). `hw` stays the first adaptor in
port order (numbers compared as numbers), `hw@PORT` is the one on that port, also for ps3mca-fuse; `adaptors` lists
them without opening any. copy and verify take two adaptors when both are named by different ports (the core still
holds one card at a time, so they are opened one after the other).
watch: one thread per adaptor, each running the old loop on its own handle, callbacks one at a time under a mutex;
events carry "port". An adaptor in use by another program is reported busy and retried each second, the others go on
(before, the whole watch ended with busy). `{"ev":"adaptors","ports":[...]}` lists every adaptor plugged in, first and
on change: a new watch is started after every command, and an adaptor unplugged meanwhile would otherwise never be
reported gone. --skip leaves ports alone: an idle PRO2 is no longer polled, but the other adaptor still is (before,
the whole watch was stopped). "No adaptor" is only said when none is plugged in, not when the only one is skipped.
App: the first adaptor reported is the main device ("hw"); another one becomes a device of its own ("hw@PORT", shown
after the main one as "Memory Card · USB 1-2") and is removed when unplugged unless mounted or busy. Every command
names its adaptor by port once that is known (Device.arg, Guard.target). Still one hardware command at a time, and a
mount of either adaptor holds both. Simulated: FAKE_CARD2 and FAKE_*2 in fake_usb.c (port 1-2), adaptors.json and
no_adaptor@/busy@/not_ready@PORT in the GUI's fake tool. Seen on the real PRO2 alone (port 3-1): adaptors and watch.

## Telling the adaptors apart, and fewer, quicker calls, 2026-12-04
With a Sony adaptor (3-1) and a PRO2 acting as one (5-4.2) both plugged in, cards in each:
- The two are byte for byte the same in every descriptor (lsusb -v, sysfs, raw descriptors). But Sony's firmware
  answers string descriptors 1 ("Renesas") and 3 ("000000000000") that the device descriptor does not list; the
  PRO2 refuses them (stall), ~2 ms either way, no claim, nothing reaches the card. `adaptors` and the watch's
  `adaptors` event now carry kind sony/emulator; the app names them so ("Memory Card · Sony adaptor",
  "MemCard PRO2") and makes the Sony one the main device whichever speaks first. Not used: GET_INTERFACE, which the
  PRO2 leaves unanswered (500 ms timeout).
- The PRO2's bulk OUT accepted nothing while an interrupt event (07) waited unread: a raw probe looked like a hung
  device. Our open reads events first, so it was never affected.
- Where the time went, per call (cat of a 964-byte file): Sony 932 ms, PRO2 2133 ms. Now 136 and 133 ms:
  - reads of whole 16-page blocks for every cluster: read-only mounts now read single clusters (cat 67 -> 15 pages,
    ls 355 -> 79, info 198 -> 94; writable mounts unchanged, they compare and rewrite whole blocks);
  - the emulated card ID (~100 pages, 0.35 s on the PRO2) at every open: now only where it is used (info, the
    check before a write, after a write); unchanged in what it hashes;
  - the MMCE ping on the PRO2 as adaptor (1 s unanswered, then a wake): a page read (AA 52) is tried first, which
    it answers at once and the Sony adaptor refuses at once (55 A4); wake no longer waits 50 ms for a second part;
  - closing joined the removal watcher, which waited up to 200 ms on the interrupt endpoint: now 50 ms;
  - a 50 ms settle sleep after claiming (claiming sends nothing): gone; 30 opens in a row on each adaptor fine;
  - read-only opens no longer wait 250 ms for old events: the removal watcher ignores events for the first
    300 ms (+150 ms per one seen) while the card is read. Writes and PS1 cards still wait.
- Calls: a load was info, ls and two cats per save (each a login and a mount). Now `ls --info` and, for saves
  whose icons are not cached, one `icons` call: a cold load of the 10-save Sony card ~25 s -> 5.7 s, of the
  9-save PRO2 card ~45 s -> 3.3 s; a load with icons cached 0.94 s. If `icons` fails the app falls back to cat.
- Found on the way (the fewer reads moved the simulated pulls): a card pulled while a writable mount read the
  journal's marks made the failed reads count as torn marks, so the journal was "discarded", a write. Now only
  ECC damage is a torn mark; any other failed read, or a card gone, stops the mount with nothing written. The
  tests now also pull the card at the last read before the first erase or program. And info no longer dies when
  the FreeMcBoot check meets a damaged folder: it reports the filesystem as damaged, as before.
- Not changed: a Sony page read is 7 round trips (81 23, 4 x 81 43 of 128 bytes, the spare, 81 81) at ~1 ms each,
  ~6.2 ms a page; larger 0x43 chunks saved 9% when tried. The PRO2 reads any page in ~3.5 ms, in order or not.

## Writing through a MemCard PRO2 plugged in as the adaptor, 2026-12-04
- The write frame is Sony's PS3 library's, as decompiled in sd2psXtd's MCA notes: `AA 57 03 <page LE32> <512 data +
  16 spare> 55 2B` (537 bytes), answered `55 5A`. The library has no PS2 erase command.
- Probed on a spare virtual card (MemoryCard1 channel 2, at first taken for channel 8; backed up first), one page in the last free cluster: 55 5A in 1.2 ms,
  read back as written, then the blank page written back over it (so no erase is needed), and the whole card re-read
  equal to the backup. The spare bytes read back are the PRO2's own ECC, not the ones sent.
- Now: page writes go by AA 57 (bridge_write); an erase (the journal's) writes blank pages; a block written whole is
  not erased first (it would double the writes). The bridge's 8 MB cards are writable under the same rules as any
  emulator (pre-backup, the virtual card's ID confirmed). Signing (FreeMcBoot) through it stays refused: untried.
- Simulated: FAKE_STATE=pro2 takes AA 57, with FAKE_CUT/FAKE_PULL_READ/FAKE_BADBLOCK; card_kinds_test runs its
  emulator write suite (refusals, pulls at reads, cuts at every stage of import/overwrite/copy/rm/restore/format) for
  both a PRO2 behind the Sony adaptor and one as the adaptor. Pulled at the very first read, the bridge says not_ready.
- On the PRO2, that card: imported OPL (24 KB) and BOOT (362 KB) exported from the FMCB card, 68 s and 86 s (60 s of
  each is the pre-backup); a separate re-read checked clean and both saves exported byte-equal to the originals; rm
  63 s; restore of the card's first backup 147 s (50 blocks, verified), after which the card's ID was its first one
  again and only block 1023, the journal's copy block, differed from the first backup.

## The PS2's own network settings in the settings editor, 2026-12-05
- Read the card in the Sony adaptor: "Your Network Configuration" (BWNETCNF) holds an index and net000.cnf in plain
  text and ifc000.dat/dev000.dat scrambled with the console's i.LINK ID (ps2sdk netcnf: inverted 16-bit words,
  rotated 1-8 bits in a cycle of 24). The known first line gives 19 of the amounts, the netcnf keywords the rest;
  re-encoding gave the files' exact bytes back. Plain files are no way around it: the reader, not the file, decides.
- gui/ps3mca/netcnf.py: learning the amounts (only a unique answer that turns every file into netcnf text), decode
  and encode, the first configuration as fields (name, automatic or manual address, netmask, gateway as the default
  route, DNS 1/2 as nameserver lines in order, link speed, PPPoE name and password), every other line kept, and a
  new folder as the PS2 writes it for the Network Adaptor (copy-protected, its icons).
- PS2 Settings has a "PS2 network" page. Reading the index adds the files it lists and the icons; the learned
  amounts and icons are kept in the data folder (netcnf/consoles.json), named by a hash, never logged. A card
  without the folder is offered the settings for a PS2 learned before; it goes on as a new save (import, so a
  backup first on emulators). Edits use put with --expect-sha, as the other settings files.
- Live, read only: the editor read all six files through the Sony adaptor in about 1.4 s and showed them.
  Not yet tried: a changed or created configuration on the PS2 itself.
- Created for that PS2, named "PS3MCA test", on the PRO2's MemoryCard1 channel 2 (backed up first): imported and
  verified, read back with the same key, icons byte-equal. The card had kept every earlier write across a channel
  switch, so the PRO2 does save to its SD card; only block 1023, the journal's copy, had been blanked by something.
  The PRO2's state through its relay (the Manage screen's client) confirmed which channel was loaded.

## Sony adaptor: reading a page in 3 pieces instead of 5, 2026-12-05
- Measured on a Sony card in the Sony adaptor (speed, reads only): 5.98 ms a page = read start 0.22 + 5 reads
  (4 x 128 data, 16 spare) ~1.12 each + finish 0.17. Pieces of 16/32/64/128 bytes: 0.33/0.49/0.78/1.32 ms, so
  ~0.2 ms a request plus ~8 us a byte: the card's link (about 1 Mbit/s), not USB, is most of it.
- Requests queued ahead (libusb async, 2 to 7 outstanding) confuse the adaptor: wrong answers, then no card until
  it is reconnected. One at a time through the async path was 52 ms a page. Not usable.
- Fewer requests: the page's 528 bytes in 3 pieces of 176 (a frame's length byte holds at most 255 with the
  6-byte header): 5.41 ms a page, a full backup 89 s instead of 98, the same bytes. Now done for cards that answer
  like Sony's (the only ones measured); any failure goes back to 128-byte pieces for the rest of the session.
  Simulated: FAKE_SHORT=1, a card that refuses more than 128 bytes at a time.

## Save files from other tools: .max .cbs .xps .sps .psv, 2026-12-05
- Research (an agent, sources in docs/SAVE_FORMATS.md): byte layouts, LZARI, the CBS RC4 state, the XPS checksum
  and the PSV signature, each checked on real files (mymcplus test data: one save in every format, two PS3 exports).
- gui/ps3mca/formats/saves.py reads all of them into psu.Save (or a PS1 .mcs) by content; lzari.py decodes,
  aes128.py checks PSV signatures (FIPS-197 vector). write_psv / write_psv_ps1 sign with a fixed seed. On the real
  files: every format unpacked to the .psu's exact files; both PS3 signatures valid; a PS1 .psv written back equal
  to the PS3's own apart from seed and signature; a PS2 one equal except junk the PS3 leaves after names.
- The app: import and drop take all of them (converted to .psu/.mcs off the UI thread, then the usual import);
  Saves > Export for PS3 (.psv). A PS1 save offered to a PS2 card, or the other way, is refused before anything.
- Sony adaptor writes: 0.19 s a block, half of it the read-back (already in the long pieces); 176-byte write
  pieces would save ~3%. Not done.

## Review of the PRO2, network and save-format work, 2026-12-15
A reviewer agent went over 8dc5f4d..d3a525b; every finding was re-run before fixing.
- PRO2 as the adaptor: its "erase" blanked a block page 0 first. Stopped between page 0 and 1 of the journal block,
  the marks read (blank, mark): "journal is inconsistent", every later write refused. Now last page first, so a stop
  leaves (mark, blank), which is discarded as unfinished. FAKE_NOTEAR=1 makes a cut AA 57 write nothing (the old cut
  wrote 200 bytes, which hid it); card_kinds cuts an rm at every step and writes again afterwards. On hardware
  (MemoryCard1-8): backup, import, export (same bytes), rm, check clean; the card's files equal the backup's.
- Network editor: a value the file cannot hold (a comma in the name, DNS 2 without DNS 1) is reported instead of
  an exception in the slot; DNS 1 and 2 are set together (clearing both left the old DNS 2 behind). Learning a key
  decodes once per trial (16 KB: 3.8 s -> 0.1 s) and refuses files over 16 KB.
- .psv: sizes summed before any copy (entries sharing bytes took 619 MB for a 2 MB file; now 18 MB, refused).
  A mixed import passes files the app reads itself straight through, so a .psx beside a .psv is no longer refused.
- Not changed: PPPoE files (a missing dhcp flag reads as manual; no real file to check against), odd-length .dat
  files (the last byte's scrambling is only checked against our own decoder).
- PRO2 as the adaptor: jb2 is no longer blanked again before a journalled write when it is still blank from our
  own last blank (forgotten on any write to it, a failed blank, a lost session, card init). Simulated: a 200 KB
  import 2046 -> 1566 page writes, rm 132 -> 116; cut at every rm step and 245 import points, all clean and writable.
  On hardware the 200 KB import went 73.8 s -> 72.0 s: 58 s of it is the pre-backup, a page write is ~1.2 ms.

## microSD adapters (MC2SIO, MX4SIO) in the Sony adaptor, 2026-12-26
- The adapter is an SD card wired to the card's lines; the PS2 drives it in SPI mode with the acknowledge wait off.
  The Sony adaptor cannot: AA 40 says 00 (no card), and an AA 42 of more than one byte is refused (55 AF), as the
  adaptor waits for an acknowledge after every byte but the last. One-byte AA 42 frames are answered, so the SD card
  works a byte per USB exchange, bits reversed (the bus sends the low bit first). Several frames in one USB write are
  refused (55 23); the adaptor is fine after. About 0.2 ms an exchange: ~4 KB/s.
- On a 64 GB Lexar (SDXC, FAT32 at sector 63): starts in 0.05 s (CMD0, CMD8, ACMD41, CMD58, CSD, CID); the top
  folder listed in 1.3 s; 11 files of /CFG copied in 2.3 s; a 26 KB PNG in 9.6 s, every chunk's CRC valid.
- sdhw_* in ps3mca_backend.c (reads only: CMD0/8/9/10/16/17/55/41/58; every sector's CRC16 checked, 3 tries).
  tool_sd.inc: FAT12/16/32 and exFAT, whole card or the first such partition (MBR, GPT), long names, a chain that
  loops or leaves the volume refused; names are never paths (/ \ : . .. replaced). sd-info, sd-ls, sd-get (a file or a
  folder tree, never over anything). The app: File > Browse microSD in Adaptor.
- The adaptor sends no insert/remove event for the adapter and AA 40 stays 00 (measured: pulled out and put back
  while listening). So the watch, whenever AA 40 says empty, sends CMD0 (about 2 ms) and reports type 4 if an SD card
  answers; a memory card never gets an SD command. The app shows the slot as "microSD adapter" with sd-info's size,
  file system and label, and Browse.
- Writing (2026-12-26): sdhw_write (CMD24, data response, busy wait, CMD13 status, then read back and compared; a
  sector stored wrongly is written again). sd-put (new or --overwrite), sd-mkdir, sd-rm (a file or an empty folder),
  all with --confirm-id (sd-info's card_id: a hash of the CID, never the serial). Order: new clusters marked used and
  filled, then the entry switched (exFAT: stream entry last), then the old clusters freed; FAT32's free count is set
  unknown until the end. A stop leaves the old contents or the new; at worst clusters marked used that nothing points
  to, the FAT copies differing, or (new long names) an orphaned long-name part: all ignored by systems, tidied by fsck.
  New long names get a unique 8.3 alias; exFAT names are hashed with the volume's own up-case table. Folders grow
  by a cluster when full (an exFAT folder stored contiguously gets a FAT chain first). Free space is searched from
  FAT32's hint, else from the end of the volume backwards.
- Tests: after every write sequence fsck.fat / fsck.exfat -n must be clean (FAT12, FAT16 with 512-byte clusters so
  folders grow, FAT32 whole and GPT, exFAT, and through the simulated adapter); mtools reads the same bytes; power cut
  at each of the 331 writes of a replacement and the 59 of a new file: old or new contents, fsck finds only the
  leftovers above. FAKE_SDRO, FAKE_SDBAD, FAKE_SDCUT. An empty slot answers one-byte AA 42 with FF (as measured), so
  the watch's probe is legal there; with a card in it still counts as illegal.
- The app (in the main window): Edit (text up to 256 KB, encoding and line endings kept), Copy from PC (up to 8 MB a
  file), New Folder, Delete, Copy to PC; every file replaced or deleted is first copied to backup_dir/sd-backups.
- test/sd_test.py: images from mkfs.fat/mtools (FAT12/16/32; whole, MBR, GPT) and exFAT built in the test and
  passed by fsck.exfat; damaged images; FAKE_STATE=sd simulates the adapter (FAKE_SDFLIP, FAKE_SDMUTE).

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

## What a PS2 makes of a card (mcman), 2026-12-28
Compared with ps2sdk's mcman (mcman_setdevinfos, mcman_checkBackupBlocks), read in source, not tried on a console:
- "Erases to zeroes" comes from the card's own answer (command 26): mcman copies only the first 0x150 bytes of page 0
  over its record, so the superblock's card_type and card_flags (0x150, 0x151) are never used. The journal code took
  it from the superblock; on a card that erases to zeroes with a 0x2b superblock, clean marks (0, 0) would have read
  as a finished copy of block 0. Now: from the card on hardware (ps2fs_erases_to_zero, card_from), from the superblock
  in images. No card seen so far erases to zeroes; format and rebuild already refuse such cards.
- Format version 1.0 (bytes 28, 30) and a root not starting with exactly "." and ".." are "unformatted" to a PS2:
  check reports them as errors, mounts are read-only, a quick format refuses 1.0 (it keeps the superblock; rebuild
  writes 1.2). Version 1.1 cards whose alloc_end counts from cluster 0 are corrected as mcman does (ps2fs_sb_adjust,
  also in info).
- check has "warnings" (shown in the app without calling the card bad): page 0 taken from the journal (a PS2 says
  unformatted until the write is finished), a superblock size or erase block size different from the card's.
- Left as they are: marks that disagree (mcman restores into the first one anyway, we refuse), the usable cluster
  count with bad blocks (ours is lower). Erased-page detection and card-change handling already match.
- test/tool_test.py t_ps2_rules.
