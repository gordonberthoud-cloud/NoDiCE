"""What Volvo's own (D2) fault codes, such as ECM-2200, point at.

From nodice/data/volvo_dtc.tsv (its first lines say where that comes from). It
covers several models, so a code can have more than one meaning and none is
confirmed for a given car: always show them all.
"""

import os

PATH = os.path.join(os.path.dirname(__file__), "data", "volvo_dtc.tsv")
UNKNOWN = "Not in NoDiCE's list of Volvo codes"

_table = None


def _codes():
    global _table
    if _table is None:
        table = {}
        try:
            with open(PATH, encoding="utf-8") as fh:
                for line in fh:
                    if not line.startswith("#"):
                        module, code, *meanings = line.rstrip("\n").split("\t")
                        table[f"{module}-{code}"] = meanings
        except (OSError, ValueError):
            table = {}
        _table = table
    return _table


def meanings(code):
    """Every meaning of a code like "ECM-2200"; [] when it isn't in the list."""
    return list(_codes().get(code, ()))


def title(code):
    """One line for the table."""
    return "  or  ".join(meanings(code)) or UNKNOWN


def detail(code):
    """The longer text for one code."""
    found = meanings(code)
    if not found:
        return (f"{code} (Volvo code)\n\nNoDiCE has no description for this one. The same fault often also shows "
                "as a standard P-code.")
    if len(found) == 1:
        what = f"{code}  {found[0]}"
    else:
        what = f"{code} can mean:\n" + "\n".join(f"  \u2022 {m}" for m in found)
    return (f"{what}\n\nThis comes from a public list that covers several Volvo models, so it isn't confirmed for "
            "your car. It names the part or signal the code is about, not what is wrong with it.")
