"""What Volvo's own (D2) fault codes, such as ECM-2200, point at.

From nodice/data/volvo_dtc.tsv (its first lines say where that comes from). The
meanings there are NoDiCE's own plain wording for the part or signal each code is
about -- generic terms, not copied description text; only the factual code->part
mapping was taken from a public list. It covers several models, so a code can
have more than one meaning and none is confirmed for a given car: always show
them all.

The P1 ME9.0 engine ECU also holds the standard P-code for each of its Volvo
codes (nodice/data/me9_volvo_pcodes.tsv). That pairing is the ECU's own, but it
is only for that ECU, so callers say when a code came from one (p1_ecm=True). For
such a code NoDiCE shows the standard OBD-II description (public-domain, from the
bundled OBD table), not the third-party list's text.
"""

import os

from . import obd

PATH = os.path.join(os.path.dirname(__file__), "data", "volvo_dtc.tsv")
UNKNOWN = "Not in NoDiCE's list of Volvo codes"

PCODE_PATH = os.path.join(os.path.dirname(__file__), "data", "me9_volvo_pcodes.tsv")

_table = None
_pcodes = None


def pcode(code, p1_ecm):
    """The P-code a P1 ME9.0 reports for "ECM-2200" ("P0141"), or None."""
    global _pcodes
    if _pcodes is None:
        table = {}
        try:
            with open(PCODE_PATH, encoding="utf-8") as fh:
                for line in fh:
                    if not line.startswith("#"):
                        volvo, sae = line.split()
                        table[f"ECM-{volvo}"] = sae
        except (OSError, ValueError):
            table = {}
        _pcodes = table
    return _pcodes.get(code) if p1_ecm else None


def _pcode_text(sae):
    """The standard text for a P-code; "" for the maker's own (P1xxx), which has none."""
    return "" if sae[1] in "13" else obd.describe(sae)[0]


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


def title(code, p1_ecm=False):
    """One line for the table."""
    sae = pcode(code, p1_ecm)
    if sae:
        return f"{sae}  {_pcode_text(sae) or '  or  '.join(meanings(code))}".strip()
    return "  or  ".join(meanings(code)) or UNKNOWN


def detail(code, p1_ecm=False):
    """The longer text for one code."""
    sae = pcode(code, p1_ecm)
    if not sae:
        return _list_detail(code)
    _title, desc, causes = obd.describe(sae)
    text = f"{code} = {sae}  {_pcode_text(sae)}".rstrip()
    text += ("\n\nThe engine ECU reports the same fault under both numbers. The pairing was read out of ECU software "
             "P010BC00; another version could differ.")
    text += f"\n\n{desc}"
    if causes:
        text += "\n\nCommon causes:\n" + "\n".join(f"  \u2022 {c}" for c in causes)
    if meanings(code):
        text += ("\n\nThe same code maps to this part or signal on other Volvo models (from a public "
                 "cross-model mapping, not confirmed for your car): " + "  or  ".join(meanings(code)))
    return text


def _list_detail(code):
    found = meanings(code)
    if not found:
        return (f"{code} (Volvo code)\n\nNoDiCE has no description for this one. The same fault often also shows "
                "as a standard P-code.")
    if len(found) == 1:
        what = f"{code}  {found[0]}"
    else:
        what = f"{code} can mean:\n" + "\n".join(f"  \u2022 {m}" for m in found)
    return (f"{what}\n\nThe code->part mapping comes from a public list that covers several Volvo models, so it "
            "isn't confirmed for your car. This names the part or signal the code is about, in NoDiCE's own plain "
            "wording, not a diagnosis of what is wrong with it.")
