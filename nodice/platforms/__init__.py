"""Per-car definitions: which buses and ECUs a platform has.

Only P1 is defined today, because that's the car we can actually test on.
Other platforms will be added as they can be verified -- see p1.py for the
pattern. Anything unverified must be clearly labelled so nobody trusts it by
accident.
"""

from . import p1

__all__ = ["p1"]
