"""Generate the Unicode 15.0 project-name fixture data. Not used at runtime."""

import sys
import unicodedata
from pathlib import Path

assert unicodedata.unidata_version == "15.0.0", "use the pinned Python 3.12 UCD"

lines = ["# Unicode 15.0.0: unassigned ranges (-) and non-ASCII full case-fold mappings (=)."]
first = None
for cp in range(0x110000):
    if unicodedata.category(chr(cp)) == "Cn":
        if first is None:
            first = cp
    elif first is not None:
        lines.append(f"-{first:X};{cp - 1:X}")
        first = None
if first is not None:
    lines.append(f"-{first:X};10FFFF")
for cp in range(0x80, 0x110000):
    char = chr(cp)
    folded = char.casefold()
    if folded != char:
        lines.append(f"={cp:X};{folded}")
data = "\n".join(lines) + "\n"
output = Path(__file__).with_name("project_unicode15.txt")
if sys.argv[1:] == ["--check"]:
    assert output.read_text(encoding="utf-8") == data, "Unicode fixture data drift"
elif len(sys.argv) == 1:
    output.write_text(data, encoding="utf-8")
else:
    raise SystemExit("use --check or no arguments")
