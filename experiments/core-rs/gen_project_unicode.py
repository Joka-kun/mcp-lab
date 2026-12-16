"""Generate the pinned Unicode 15.0 Git/project projection data."""

import sys
import unicodedata
from itertools import batched
from pathlib import Path

assert unicodedata.unidata_version == "15.0.0", "use the pinned Python 3.12 UCD"

lines = ["# Unicode 15.0.0: unassigned (-), casefold (=), nonprintable assigned (!), alnum (+)."]


def append_ranges(tag, predicate, start=0, group=1):
    ranges = []
    first = None
    for cp in range(start, 0x110000):
        if predicate(chr(cp)):
            if first is None:
                first = cp
        elif first is not None:
            ranges.append(f"{first:X};{cp - 1:X}")
            first = None
    if first is not None:
        ranges.append(f"{first:X};10FFFF")
    lines.extend(tag + ",".join(row) for row in batched(ranges, group))


append_ranges("-", lambda char: unicodedata.category(char) == "Cn")
for cp in range(0x80, 0x110000):
    char = chr(cp)
    folded = char.casefold()
    if folded != char:
        lines.append(f"={cp:X};{folded}")
append_ranges("!", lambda char: not char.isprintable() and unicodedata.category(char) != "Cn", start=0x80, group=8)
append_ranges("+", str.isalnum, start=0x80, group=8)
data = "\n".join(lines) + "\n"
output = Path(__file__).with_name("project_unicode15.txt")
if sys.argv[1:] == ["--check"]:
    assert output.read_text(encoding="utf-8") == data, "Unicode fixture data drift"
elif len(sys.argv) == 1:
    output.write_text(data, encoding="utf-8")
else:
    raise SystemExit("use --check or no arguments")
