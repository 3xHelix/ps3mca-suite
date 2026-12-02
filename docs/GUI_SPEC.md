# UI spec (user's request, with adjustments)
Desktop management app for ps3mca-fuse: physical PS2 cards via USB adaptor + .ps2/.mc2/.vmc images.

VISUAL: modern dark. Deep navy/near-black, cyan-blue #1ea0ff accents with subtle neon glow,
monospace for technical values, clean sans elsewhere (Inter/Noto Sans, Hack if present, with
fallbacks). Nostalgic nod to a console memory-card browser: cards as stylised slot tiles with
capacity bars; saves as an icon grid on a soft gradient stage where the selected save glows.
A polished pro tool suite, not a toy: dense where needed.

LAYOUT: menu bar File/Card/Saves/Tools/Help with shortcuts shown. Toolbar: Mount, Unmount,
Backup, Restore, Clone, Format, Refresh. Left sidebar "Devices": physical card + opened images
with badge (Unmounted / Mounted RO / Mounted RW / Busy / Error). Main tabs: 1 Contents (icon-grid
and table view: icon, region, title, product code, identifier, size KB, modified; multi-select,
drag-drop, context menu). 2 Details (type, capacity, free/used bar, page/cluster/block, ECC,
format, FAT/IFC, card ID, MagicGate info, mount point + options). 3 Log (live driver output and
operation history). Right inspector: details + animated 3D icon of the selected save. Status bar:
operation progress, mount state, free space, driver version.

FEATURES: mount/unmount with explicit RO/RW toggle, mountpoint picker, warning before RW. Card
detection + automount Off / RO / "Ask for RW" (RW never happens without a click), hot-plug
notifications. Wizards (source, destination, verify, progress, result): Backup, Restore, Clone
card->card (one adaptor: backup to temp image, prompt to swap, require a DIFFERENT card_id,
restore), clone card->file, file->card. New blank image. Save copy/move/delete/import/export;
dual-pane card-to-card view with conflict prompt and free-space check. Move = copy, verify, then
delete. Format: PS2 native only; FAT32/exFAT shown as unavailable with the reason (the adaptor is
not a block device, no console or PC could read it, FAT32 needs ~33 MB, and it would destroy a
signed FreeMcBoot). FreeMcBoot tool: check GitHub israpps/FreeMcBoot-Installer releases only on
click, show version/changelog, download with size/sha256 display into the app data dir, detect
FMCB on the card, guide the user through the official on-console installer (boot file is signed
per card; say so; never fake an install). Settings: default mount options, automount, backup
folder, accent, driver path, key file path.

UX: destructive actions (format, restore, overwrite, delete, RW mount) need typed or explicit
confirmation naming the device and card ID; typed for format/restore. Extra warning if the card
has FMCB. Long operations non-blocking, cancellable where the tool says so, progress + ETA.
Closing the window during an operation asks; during flash writes it refuses. Empty, error and
loading-skeleton states. Keyboard shortcuts in menus. Never report success unless the tool's
result event says so.
