# Save files from other tools

The app reads PS2 and PS1 saves in the formats other tools write, and writes PS3 saves. The format is told by the
file's first bytes, never its name. Code: `gui/ps3mca/formats/saves.py` (with `lzari.py` and `aes128.py`).

| Format | Made by | First bytes | Inside | The app |
|---|---|---|---|---|
| `.psu` | uLaunchELF, mymc, this app | a PS2 folder entry | plain | reads, writes |
| `.max` | Action Replay Max, Max Drive | `Ps2PowerSave` | LZARI-compressed; CRC-32 of the whole file | reads |
| `.cbs` | CodeBreaker | `CFU\0` | zlib, then RC4 from a fixed 256-byte state | reads |
| `.xps`, `.sps` | X-Port, SharkPort, Xploder (one format) | `\x0d\0\0\0SharkPortSave` | plain, 250-byte entries, a checksum | reads |
| `.psv` | a PS3 (export of PS2 and PS1 saves) | `\0VSP` | plain, HMAC-SHA1 signed | reads (signature checked), writes |
| `.mcs` | PS1 tools | `Q` + `SC` at 128 | one PS1 save | reads, writes |

- `.max` keeps no times or modes: the import takes the time it is done, as a PS2 does when it copies. Its size at
  0x50 is unreliable, so the stream is read to the end of the file; the coder looks ahead past the end, which is
  read as zero bits.
- `.cbs`: writers disagree whether the folder's mode is at 0x48 or 0x4C; both are tried.
- `.xps`: modes are big-endian; folder modes carry 0x0080, which the import drops (only files have it on a PS2).
- `.psv`: the signature is HMAC-SHA1 over the whole file (signature zeroed), its key derived from the 20-byte seed at
  0x08 with AES-128 and the PS3's published keys. An imported file is checked: valid, unsigned (all zero) or
  changed; a changed one is imported with a warning, as people edit them on purpose. Exports use one fixed seed,
  as every tool does, and are named as the PS3 looks for them (`USB:/PS3/EXPORT/PSV/`): the first 12 characters
  of the save's name, the rest in hexadecimal, `.PSV`.
- Every import goes through the same checks as a `.psu`: names a PS2 accepts, no folders inside a save, no name
  twice, sizes a card can hold.

Checked against real files of each kind (the test data of mymcplus: one save as `.psu`, `.max`, `.cbs`, `.xps`,
`.sps`, and two files a PS3 exported). Those are commercial saves and are not part of this project; the tests build
their own files, and check real ones only when `PS3MCA_SAVE_SAMPLES` names a folder of them.

Sources: mymc by Ross Ridge (public domain), mymcplus (GPLv3), bucanero's psv-save-converter, Apollo and ps2vmc-tool
(GPLv3), dots-tb's ps3-psvresigner (GPLv3), PSV-Exporter (MIT), Okumura's LZARI.C. The code here was written from
their descriptions.

Not known yet, and only real software or a PS3 can tell: whether the original Action Replay, CodeBreaker and
X-Port PC programs accept files written the way the readers here accept them (the app does not write those
formats), and whether a PS3 cares about a `.psv`'s file name or file order.
