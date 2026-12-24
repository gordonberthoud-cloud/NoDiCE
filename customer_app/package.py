"""A tune as it travels from the store: only the bytes it changes.

It holds no complete engine file. It is applied to the software read out of the
customer's own car, and only if that is byte for byte the version it was made
for. The old bytes are in it too, so a tune can also be taken out again.
"""

import hashlib
import json

# What a flash can change. The rest (boot area, serial numbers) differs from
# one computer to the next, so it is left out of every comparison.
AREAS = {
    "ecu": ((0x020000, 0x090000), (0x0A0000, 0x200000)),
    "tcu": ((0x008000, 0x080000),),
}
SIZES = {"ecu": 0x200000, "tcu": 0x80000}
PART_NAMES = {"ecu": "engine", "tcu": "gearbox"}


class PackageError(ValueError):
    """The tune can't be used on this software."""


def fingerprint(part, image):
    """What makes two computers' software 'the same'."""
    if len(image) != SIZES[part]:
        raise PackageError(f"The {PART_NAMES[part]} software has the wrong size.")
    h = hashlib.sha256()
    for lo, hi in AREAS[part]:
        h.update(image[lo:hi])
    return h.hexdigest()


def make(part, stock, tuned):
    """The package that turns `stock` into `tuned`."""
    before, after = fingerprint(part, stock), fingerprint(part, tuned)
    changes = []
    for lo, hi in AREAS[part]:
        a = lo
        while a < hi:
            if stock[a] == tuned[a]:
                a += 1
                continue
            end = a
            while end < hi and stock[end] != tuned[end]:
                end += 1
            changes.append([a, stock[a:end].hex(), tuned[a:end].hex()])
            a = end
    return {"part": part, "before": before, "after": after, "changes": changes}


def _swap(pkg, image, old, new, start, finish, wrong):
    part = pkg["part"]
    if fingerprint(part, image) != pkg[start]:
        raise PackageError(wrong)
    out = bytearray(image)
    for change in pkg["changes"]:
        at, was, now = change[0], bytes.fromhex(change[old]), bytes.fromhex(change[new])
        inside = any(lo <= at and at + len(now) <= hi for lo, hi in AREAS[part])
        if not inside or len(was) != len(now) or out[at:at + len(was)] != was:
            raise PackageError("The tune file is damaged.")
        out[at:at + len(now)] = now
    if fingerprint(part, bytes(out)) != pkg[finish]:
        raise PackageError("The tune file is damaged.")
    return bytes(out)


def apply(pkg, stock):
    """`stock` with the tune in it, or PackageError."""
    return _swap(pkg, stock, 1, 2, "before", "after",
                 "This tune was made for different software than the car has.")


def undo(pkg, tuned):
    """`tuned` with the tune taken out again, or PackageError."""
    return _swap(pkg, tuned, 2, 1, "after", "before", "This tune is not what's in the car.")


def dumps(packages):
    """The download: the packages plus a check that it arrived whole."""
    body = json.dumps(packages, sort_keys=True)
    return json.dumps({"sha256": hashlib.sha256(body.encode()).hexdigest(), "body": body})


def loads(text):
    try:
        outer = json.loads(text)
        body = outer["body"]
        good = hashlib.sha256(body.encode()).hexdigest() == outer["sha256"]
    except (ValueError, KeyError, TypeError, AttributeError):
        good = False
    if not good:
        raise PackageError("The download arrived damaged. Nothing was changed; please try again.")
    return json.loads(body)
