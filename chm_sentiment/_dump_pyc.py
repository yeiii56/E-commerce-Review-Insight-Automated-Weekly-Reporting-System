import marshal
import importlib.util
import os
import sys
import types

base = r"C:/Users/33368/CodeBuddy/20261012135054/chm_sentiment/chm/__pycache__"
out = r"C:/Users/33368/CodeBuddy/20261012135054/chm_sentiment/_pyc_dump.txt"

MAGIC = importlib.util.MAGIC_NUMBER


def walk(co, depth, f):
    pad = "    " * depth
    f.write(f"{pad}## CODE {co.co_name}  args={co.co_varnames[:co.co_argcount]}\n")
    doc = co.co_consts[0] if co.co_consts and isinstance(co.co_consts[0], str) else None
    if doc:
        f.write(f"{pad}   doc: {doc!r}\n")
    f.write(f"{pad}   names: {co.co_names}\n")
    consts = [c for c in co.co_consts if not hasattr(c, "co_name")]
    f.write(f"{pad}   consts: {consts!r}\n")
    for c in co.co_consts:
        if hasattr(c, "co_name"):
            walk(c, depth + 1, f)


with open(out, "w", encoding="utf-8") as f:
    for fn in sorted(os.listdir(base)):
        p = os.path.join(base, fn)
        with open(p, "rb") as fh:
            data = fh.read()
        assert data[:4] == MAGIC, fn
        code = marshal.loads(data[16:])
        f.write("\n" + "#" * 90 + "\n")
        f.write(f"# FILE {fn}\n")
        f.write("#" * 90 + "\n")
        walk(code, 0, f)
print("ok")
