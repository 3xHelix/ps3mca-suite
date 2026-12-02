#!/usr/bin/env python3
"""A fake fusermount3 -u for fake_fuse.py."""
import json
import os
import sys

STATE = os.environ["FAKE_TOOL_STATE"]
with open(os.path.join(STATE, "mounts.log"), "a") as f:
    f.write(json.dumps(["UNMOUNT"] + sys.argv[1:]) + "\n")
assert sys.argv[1] == "-u" and len(sys.argv) == 3, "never lazy"
if os.path.exists(os.path.join(STATE, "unmount_busy")):
    print("target is busy", file=sys.stderr)
    sys.exit(1)
p = os.path.join(STATE, "mounts.json")
json.dump([m for m in json.load(open(p)) if m["mountpoint"] != sys.argv[2]], open(p, "w"))
