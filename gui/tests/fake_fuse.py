#!/usr/bin/env python3
"""A fake ps3mca-fuse: records the mount in $FAKE_TOOL_STATE/mounts.json. Mounts nothing."""
import json
import os
import sys
import time

STATE = os.environ["FAKE_TOOL_STATE"]
args = sys.argv[1:]
with open(os.path.join(STATE, "mounts.log"), "a") as f:
    f.write(json.dumps(args) + "\n")
opts = []
if args[0] == "-o":
    opts, args = args[1].split(","), args[2:]
src, mp = args
if (src == "hw" or src.startswith("hw@")) and os.path.exists(os.path.join(STATE, "hw.lock")):
    with open(os.path.join(STATE, "OVERLAP"), "a") as f:
        f.write("fuse\n")
if os.path.exists(os.path.join(STATE, "fuse_fails")):
    print("Cannot open hw: key 00112233445566778899aabbccddeeff refused", file=sys.stderr)
    sys.exit(1)
time.sleep(.05)
p = os.path.join(STATE, "mounts.json")
m = json.load(open(p)) if os.path.exists(p) else []
st = os.stat(mp)
m.append({"mountpoint": mp, "ro": "ro" in opts, "id": int(time.monotonic() * 1000), "pid": 4242, "source": src,
          "dev": [os.major(st.st_dev), os.minor(st.st_dev)]})
json.dump(m, open(p, "w"))
