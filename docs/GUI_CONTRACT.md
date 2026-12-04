# GUI architecture contract

App name: "PS3MCA Suite" (earlier "ps2mc Studio"). Python 3 + PySide6 (QtWidgets), numpy, Pillow; nothing
else. Run: `gui/ps3mca-suite`. No Sony logos, artwork or sounds.

## Safety rules (everyone, no exceptions)
- The user's PHYSICAL CARD is irreplaceable and may be mounted at ~/ps3mca-card.
  During development NEVER: run any binary with source `hw`, open USB 054c:02ea,
  mount/unmount ~/ps3mca-card, signal a ps3mca-fuse you did not start, or read
  ~/ps3mca.ini. Test only on images in a mktemp dir. `backups/*.ps2` are
  read-only originals: copy them first, chmod the copy. Never write to backups/.
- Build into your own temp dir (copy the tree or override BUILD_DIR/TARGET).
- No git, sudo, dnf or pip. `rm`, `mv`, `cp` are aliased interactive: use `command rm`.
- Never log keys. Filenames/titles from cards are untrusted: no shell strings,
  no path joins without validation, render as plain text (never rich text/HTML).
- All parsers of card content must survive arbitrary bytes.

## Ownership
- Agent A: src/tool.c, src/*.c edits needed for it, Makefile, test/tool_test.py
- Agent B: gui/ps3mca/formats/*.py (psu, icon_sys, icon_model, titles), gui/ps3mca/render3d.py,
  gui/tests/test_formats.py
- Agent C: everything else in gui/

## ps3mca-cli (Agent A)
`ps3mca-cli CMD [opts] SRC ...`; SRC/DST is `hw`, `hw@PORT` or an image path. `hw` is the first
adaptor in USB port order, `hw@PORT` the one on that port ("BUS-PORT.PORT...", as Linux names it,
e.g. hw@3-1.2; see `adaptors`). Wherever `hw` appears below, `hw@PORT` may be given. copy and verify
take two adaptors only if both are named by their (different) ports. stdout is JSON
lines, flushed; human text on stderr. Last line is exactly one of
  {"ev":"result", ...}            exit 0
  {"ev":"error","code":C,"msg":M} exit 1
C: usage no_card removed busy auth ecc io space exists notfound readonly mismatch
   badfs unsupported cancelled confirm not_ready (the adaptor answers but has no card
   ready, or stopped answering: a MemCard PRO2 in adaptor mode without a PS2 card)
Progress: {"ev":"progress","phase":P,"done":N,"total":T,"cancellable":bool}, max ~10/s.
SIGTERM/SIGINT cancels when cancellable (partial output files removed, card
untouched); while flash is being written it is deferred until a consistent point.

  version
  info SRC            result: kind(hw|image) path format("ps2"|"raw") total_bytes
                      pages page_size pages_per_cluster cluster_size pages_per_block
                      clusters alloc_offset alloc_end max_alloc rootdir ifc[] bad_blocks[]
                      backup_blocks[2] version flags ecc(bool) card_type free_kb used_kb
                      total_kb card_id(null for images) auth("magicgate"|"none")
                      journal("clean"|"pending") formatted(bool) fmcb(bool) keyfile(path only)
  ls SRC              result: entries[] flat: path dir size mode created modified (unix s) protected
  cat SRC PATH OUT    extract one file (OUT must not exist)
  export SRC DIR OUT.psu
  import DST IN.psu [--as NAME] [--overwrite]
  copy SRC DIR DST [--as NAME] [--overwrite]   image<->image or hw<->image, one save folder
  rm DST DIR
  backup SRC OUT [--format ps2|raw]            then re-read and compare (--no-verify to skip)
  restore IMG DST [--pre-backup FILE]          DST hw or image
  verify A B          compare logical data; result: equal(bool) blocks_differ[] sha256_a sha256_b
  check SRC           full consistency + ECC scan; result: errors[] ecc_corrected ecc_bad lost_clusters
  convert IN OUT --format ps2|raw
  create OUT --size MB --format ps2|raw        8 16 32 64 128; OUT must not exist
  format DST          native quick format: keep superblock/geometry, rewrite FAT and root
  watch               hw only, long-running: sends only AA40 and reads interrupt 0x83 (and,
                      when the adaptor answers 55 AF, one AA52 read of page 0 to wake an
                      emulator acting as the adaptor; see docs/CARD_KINDS.md);
                      {"ev":"card","present":bool,"type":0|1|2|3} at start and on change
                      (3: the adaptor has no card ready, present false),
                      {"ev":"adaptor","present":bool}; exits cleanly on SIGTERM.
                      Watches every adaptor, each from its own thread; every card and adaptor
                      event carries "port" ({"ev":"adaptor","present":false} without one: no
                      adaptor at all). {"ev":"adaptor","present":true,"busy":true,"port":P}: in use
                      by another program (retried, the others go on). {"ev":"adaptors","ports":[..]}
                      first and on every change: all adaptors plugged in, skipped ones too; one
                      not listed is gone, also if it went while nothing watched; with
                      "kinds":[..] in the same order: sony, emulator (a MemCard PRO2 acting
                      as the adaptor) or unknown.
                      --skip P1,P2: leave those ports alone (an idle MemCard PRO2).
  adaptors            the adaptors plugged in, claiming none: result adaptors[] of {port, name, kind}
                      (kind from one standard string request each, see docs/CARD_KINDS.md)
  ls SRC --info       ls, and under "info" what `info` gives, in one call (one login, one look);
                      entries null if the filesystem cannot be read (a plain `ls` says why)
  icons SRC OUTDIR [--only FILE]   per save folder (or those listed in FILE, one per line):
                      icon.sys and the icon it names, written to OUTDIR as N.sys and N.ico;
                      result icons[] of {folder, sys_path, sys_file, icon_path, icon_file}
                      (the last four only for what was there)

Options: --keys PATH. Every command that writes to `hw` REQUIRES --confirm-id ID equal
to the live card_id, checked after opening and before any write, else code confirm.
card_id: 16 hex chars of a one-way hash of CardIV+CardMaterial (never print those).
`restore`/`format` to hw additionally REQUIRE --pre-backup FILE (must not exist): back up
and verify first; abort if that fails. `restore` refuses (mismatch) on different geometry,
or if either side lists bad blocks; skips backup blocks; writes only differing blocks,
journalled, data first and superblock/FAT/directory area last; then verifies. Image writes
(import/copy/rm) go to the core and leave the image fsck-clean. Save folders replaced with
--overwrite must never be lost if the operation fails: write under a temporary name, then
swap. PSU: standard 512-byte dirents, data padded to 1024; keep modes/timestamps.
file_backend takes flock (EX writable, SH read-only, non-blocking -> busy).

## formats + render (Agent B)
  formats.psu: parse(bytes)->Save(name, files:[(name,bytes,mode,created,modified)]); build(Save)->bytes
  formats.icon_sys: parse(bytes)->IconSys(title_line1,title_line2,icon_normal,icon_copy,icon_delete,
      bg_opacity,bg_colors[4],light_dirs[3],light_colors[3],ambient) or None
  formats.icon_model: parse(bytes)->IconModel(shapes: ndarray[S,V,3], normals[V,3], uvs[V,2],
      colors[V,4], texture: ndarray[128,128,4]|None, frames, anim_speed) ; raises IconError only
  formats.titles: product_code(folder)->"SLUS-21376"|None, region(code)->"NTSC-U"|"PAL"|"NTSC-J"|...,
      kind(folder, has_icon)->"save"|"system"|"app"|"folder"
  render3d.IconRenderer(size): render(model, iconsys, t_seconds, yaw)->QImage, CPU only (numpy
      vectorised z-buffer raster) so it works headless; >=30 fps at 256px for a typical icon
      (measure on the real ones). Thumbnails cached by caller.

## UI (Agent C): see the spec in docs/GUI_SPEC.md
The UI reaches cards only through:
  ToolBackend - QProcess on ps3mca-cli (never a shell), one hw process at a time, queue;
                `watch` is stopped and waited for before any other hw command or mount, and
                restarted after.
  MountBackend - the mounted folder, for saves while mounted. Mount/unmount reuse the logic in
                desktop/ps3mca-card (fusermount3 -u only, never -z; wait for the daemon).
  DemoBackend - `--demo` fixtures for screenshots and tests (no hardware).
At startup never mount, write, or claim hw if a mount of it already exists: adopt it.

## Additions, 2026-12-01
- info: fault ("", "unformatted", "superblock", "filesystem"); system "ps1" on PS1 cards and sony_id. format --rebuild.
- PS1 (docs/PS1_SUPPORT.md): card_id is a contents fingerprint, returned by every write as the new card_id; all hardware
  writes need --confirm-id and --pre-backup. `undelete DST NAME`; ls: deleted[]. Saves appear as NAME/save.mcs, NAME/icon.ps1.
  create --size ps1. PS1 and PS2 cards are never combined (unsupported).
- info on PS2 cards: maker ("sony" | "third-party" | "mmce" | "unknown" | ""), login, mmce (hex), readonly. Writing to a
  readonly card gives code `readonly`.
