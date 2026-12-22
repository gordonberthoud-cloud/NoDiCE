"""Turn byte-count progress into "which address is being written".

Gordon (2026-12-21): show on the loading bar which address the flash is
writing as it goes. The write loops already report how many bytes they've
done, in order, region by region; this wraps that callback and works out the
flash address from it, so the write code itself (the byte path to the ECU)
doesn't change.
"""


def track_address(regions, on_progress=None, on_address=None, step=0x100):
    """regions: [(start_address, length), ...] in the order they're written.
    Returns a progress callback (n bytes done) that also calls
    on_address(address) whenever the position moves into a new `step`-sized
    piece (so the screen isn't flooded)."""
    on_progress = on_progress or (lambda n: None)
    if on_address is None:
        return on_progress
    regions = [(int(a), int(n)) for a, n in regions if n]
    state = {"done": 0, "last": None}

    def where(done):
        before = 0
        for start, length in regions:
            if done < before + length:
                return start + (done - before)
            before += length
        if regions:
            start, length = regions[-1]
            return start + length - 1
        return None

    def cb(n):
        on_progress(n)
        state["done"] += n
        addr = where(state["done"])
        if addr is None:
            return
        piece = addr // step if step else addr
        if piece != state["last"]:
            state["last"] = piece
            on_address(addr)

    if regions:
        on_address(regions[0][0])
        state["last"] = regions[0][0] // step if step else regions[0][0]
    return cb
