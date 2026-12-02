#!/usr/bin/env bash
# Mounts throwaway images through FUSE and checks them with fsck.py.
# Never touches hardware. Optional: CARD=backup.ps2 smoke_test.sh also tests a copy
# of a real card backup.
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1
exec </dev/null
T=$(mktemp -d); M=$T/mnt; mkdir "$M"; FAIL=0
trap 'fusermount3 -uz "$M" 2>/dev/null; rm -rf "$T"' EXIT
ok() { if [ "$2" = "$3" ]; then echo "  PASS: $1"; else echo "  FAIL: $1 (got '$2', want '$3')"; FAIL=1; fi; }
t()  { local n=$1; shift; "$@" >/dev/null 2>&1; ok "$n" $? 0; }
no() { local n=$1; shift; "$@" >/dev/null 2>&1; [ $? -ne 0 ]; ok "$n" $? 0; }
up() { ./ps3mca-fuse "$@" "$M" 2>>"$T/log" || { echo "  FAIL: mount $*"; tail -5 "$T/log"; exit 1; }; }
dn() { fusermount3 -u "$M"; for _ in $(seq 100); do pgrep -f "ps3mca-fuse.*$M" >/dev/null || break; sleep .05; done; }
make >/dev/null 2>"$T/b" || { cat "$T/b"; exit 1; }
ok "builds without warnings" "$(grep -ci warning "$T/b")" 0
for f in "8 528" "8 512" "16 528" "32 528" "64 512" "128 512"; do set -- $f
  echo "== $1 MB, $2-byte pages"; I=$T/c$1-$2
  truncate -s $(( $1 * 2048 * $2 )) "$I"; ./ps3mca-fuse -o format "$I" 2>>"$T/log"
  up "$I"; t mkdir mkdir "$M/D"; head -c 700000 /dev/urandom >"$T/r"
  t "copy" cp "$T/r" "$M/D/r"; t "read back" cmp "$T/r" "$M/D/r"
  J=(); for i in $(seq 40); do (echo "$i" >"$M/D/p$i") & J+=($!); done; wait "${J[@]}"
  b=0; for i in $(seq 40); do [ "$(cat "$M/D/p$i")" = "$i" ] || b=$((b+1)); done; ok "parallel writes" $b 0
  t rename mv "$M/D/p1" "$M/D/x"; t "replace" mv "$M/D/p2" "$M/D/x"; ok "replaced" "$(cat "$M/D/x")" 2
  mkdir "$M/E"; t "move across dirs" mv "$M/D/x" "$M/E/x"; t "move dir" mv "$M/E" "$M/D/E"; ok moved "$(cat "$M/D/E/x")" 2
  no "rmdir non-empty refused" rmdir "$M/D"; no "long name refused" touch "$M/$(printf 'b%.0s' $(seq 200))"
  touch -d "2001-02-03 04:05:06" "$M/D/r"; ok mtime "$(stat -c %y "$M/D/r" | cut -c1-19)" "2001-02-03 04:05:06"
  truncate -s 100 "$M/D/p3"; truncate -s 5000 "$M/D/p3"; ok "truncate" "$(tail -c +3 "$M/D/p3" | tr -d '\0' | wc -c)" 0
  if [ "$1" = 8 ]; then dd if=/dev/zero of="$M/big" bs=64k >/dev/null 2>&1; ok "fills to ENOSPC" $(( $(df --output=avail -k "$M" | tail -1) < 64 )) 1
    t "delete when full" rm -f "$M/big"; fi
  dn; up "$I" -o ro; t "persists" cmp "$T/r" "$M/D/r"; no "ro refuses writes" touch "$M/no"; dn
  t "independent fsck" python3 -I test/fsck.py "$I"
done 2>&1
if [ -f "${CARD:-}" ]; then echo "== real card copy"; cp "$CARD" "$T/card"; chmod 600 "$T/card"
  python3 -I test/fsck.py "$T/card" "$T/a.json" >/dev/null; up "$T/card" -o ro
  python3 - "$M" "$T/a.json" <<'P'
import sys,json,hashlib,os
m,j=sys.argv[1:];want=json.load(open(j))
got={"/"+os.path.relpath(os.path.join(d,f),m):hashlib.sha256(open(os.path.join(d,f),"rb").read()).hexdigest() for d,_,fs in os.walk(m) for f in fs}
print("  PASS: all %d files hash-identical"%len(want) if got==want else "  FAIL: content differs"); sys.exit(got!=want)
P
  [ $? = 0 ] || FAIL=1; dn; up "$T/card"; t "write to copy" cp /etc/os-release "$M/OPL/zz"; t "delete" rm -f "$M/OPL/zz"; dn
  python3 -I test/fsck.py "$T/card" "$T/b.json" >/dev/null; ok "copy consistent" $? 0; t "other files unchanged" cmp "$T/a.json" "$T/b.json"; fi
[ "$FAIL" = 0 ] && echo "RESULT: all passed" || echo "RESULT: FAILURES"
exit $FAIL
