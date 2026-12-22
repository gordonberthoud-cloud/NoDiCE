# NoDiCE: flash or read a Volvo P1 Bosch ME9.0 from the WiCAN Pro's memory card.
#
# Runs on the WiCAN Pro (firmware 6.0.0-beta.17 or newer), started as an async
# run. The job file comes from nodice/wican.py, which also documents its
# layout. The ECU side is NoDiCE's fast loader (firmware/fastloader), or
# Volvo's own when the job brings that one: see "Volvo's loader" below.
#
# Parameters:
#   job     the job file without its part number, "/sd/....": the WiCAN takes
#           files of 2 MB at most, so the job is <job>.0, <job>.1 and so on
#   mode    "compare" (the default) changes nothing: it says what differs.
#           "flash" writes. "read" copies the flash to the memory card.
#   where   "bench" or "car", needed for "flash". With "bench" the script stops
#           when it finds itself in a car: see stop_in_a_car().
#   regions "read" only: [[start, end], ...] in whole 256-byte units
#   out     "read" only: where to, "/sd/....". Every region is cut into pieces of
#           128 KB, which become <out>.0, <out>.1 and so on. For each one the
#           log gets a line "#part <number> <CRC-32 the ECU calculated>".
#   gap_us  least time between frames (default 0)
#
# If a flash fails or the WiCAN restarts, leave the ECU powered and start the
# same job again. With the fast loader, blocks that are already right are skipped. The markers that
# tell the ECU its software is complete are erased first and written last, so
# until then an ECU that loses power waits in its own bootloader.
#
# How the end shows in the status: a run whose last phase is "written" or
# "failed" has written to the ECU, and the car is still asleep. It wakes from
# outside this script: see sleep_buses().

import json
import gc

var TX_ID = 0x000FFFFE
var FLASH_END = 0x200000
var PART = 0x20000        # size of every part of the job file but the last
var PIECE = 4096          # data bytes per piece (then its CRC frame)
var PER_FRAME = 7
var SENDS = 6             # times a piece is sent before giving up
var BLOCK_TRIES = 3       # times a flash block is erased and written

# loader commands (firmware/fastloader/src/protocol.h); an answer is +0x40
var C_HELLO = 0x31, C_PEEK = 0x32, C_IDENT = 0x33, C_READ = 0x34, C_ABORT = 0x36, C_WRITE = 0x38
var C_WBLOCK_END = 0x39, C_WBLOCK_RETRY = 0x3A, C_UNLOCK = 0x3B, C_CRC = 0x3C, C_ERASE = 0x3E
var R_ERROR = 0x7F
var E_OK = 0x00, E_STATE = 0x0B, E_UNKNOWN = 0x0C

var job = flash_param('job')
var gap_us = flash_param('gap_us')
if gap_us == nil gap_us = 0 end
var last_tx = 0
var ecu_id = nil          # the CAN ID the ECU answers with, once we know it
var heard = nil           # the CAN ID of the last answer
var data_at = 0           # where the frames start in the job file
var done_bytes = 0
var total_bytes = 0
var resends = 0
var committed = false
var MARK = '/sd/nodice/asleep'   # nodice_wake.be reads this
var body_asleep = false

# Three kinds of error: 'job_error' ends the run, 'loader_error' is the ECU
# refusing or not answering, 'flash_error' is the WiCAN's own (a frame didn't
# go out). While writing, the last two are retried.
def fail(msg)
  raise 'job_error', msg
end

def hex(v) return format('0x%X', v) end

# bytes.get() makes a 32-bit value signed
def u32(b, off) return b.get(off, -4) & 0xFFFFFFFF end

# ---- the job file ----------------------------------------------------------

def read_file(off, n)
  var out = bytes()
  while n > 0
    var want = n > 4096 ? 4096 : n
    var at = off % PART
    if want > PART - at want = PART - at end
    var got = nil
    for i: 0..3
      got = flash_file_read(f"{job}.{off / PART}", at, want)
      if got != nil && size(got) == want break end
      got = nil
      sleep_ms(50)
    end
    if got == nil fail(f"the memory card gave no data at {off} of {job}") end
    out += got
    off += want
    n -= want
  end
  return out
end

# Does the job bring Volvo's loader?
def stock(man) return man.find('stock') == true end

# The ECU's own bootloader, and the block it uses.
def protected(lo, hi) return lo < 0x20000 || (lo < 0xA0000 && hi > 0x90000) end

def load_job()
  var first = job != nil ? flash_file_size(job + '.0') : nil
  if first == nil fail('there is no job file') end
  var head = first >= 20 ? read_file(0, 20) : bytes()
  if size(head) != 20 || head[0..3] != bytes('4E574A31') fail('that is not a NoDiCE job file') end
  var mlen = u32(head, 4), fsize = u32(head, 8)
  var whole = fsize >= 20 && fsize % 4 == 0 && mlen <= fsize - 20
  var at = 0
  while whole && at < fsize
    var want = fsize - at > PART ? PART : fsize - at
    whole = flash_file_size(f"{job}.{at / PART}") == want
    at += want
  end
  if !whole fail('the job file is incomplete: send it again') end
  flash_phase('check the file')
  var a = 0, b = 0, off = 20
  while off < fsize
    var n = fsize - off
    if n > 4096 n = 4096 end
    var d = read_file(off, n)
    var i = 0
    while i < n
      a += d.get(i, -4)      # signed, which the masks below take care of
      b += a
      i += 4
    end
    a = a & 0xFFFFFFFF
    b = b & 0xFFFFFFFF
    off += n
    if off % 0x10000 < 4096
      flash_progress(off, fsize)
      gc.collect()
    end
  end
  if a != u32(head, 12) || b != u32(head, 16)
    fail('the job file is damaged: send it again')
  end
  var man = json.load(read_file(20, mlen).asstring())
  if man == nil || man.find('v') != 1 fail('this script does not know that job file') end
  var boot = man.find('boot') == true     # the user allowed boot area writes
  for blk: man['blocks']
    var lo = blk[0], hi = blk[1]
    if hi > FLASH_END || (!boot && protected(lo, hi))
      fail(f"the job wants to write the boot area ({hex(lo)}): refused")
    end
    for w: blk[3]
      if w[0] < lo || w[0] + w[1] > hi fail('this script does not know that job file') end
    end
  end
  if stock(man)
    for w: man['writes']
      if w[0] + w[1] > FLASH_END || protected(w[0], w[0] + w[1])
        fail(f"the job wants to write the boot area ({hex(w[0])}): refused")
      end
    end
  end
  data_at = 20 + mlen
  return man
end

# ---- frames ----------------------------------------------------------------

def tx(frame)
  if gap_us > 0
    while flash_micros() - last_tx < gap_us end
  end
  flash_can_send(TX_ID, frame, true)
  last_tx = flash_micros()
end

def command(code, arg, n)
  var f = bytes()
  f.add(0x7A, 1)
  f.add(code, 1)
  f.add(arg != nil ? arg : 0, -4)
  f.add(n != nil ? n : 0, -2)
  return f
end

# The next frame on the bus, or nil. In a car other modules may talk too.
def next_frame(timeout_ms)
  return flash_can_recv(timeout_ms, ecu_id)
end

# The next answer from the ECU's bootloader or loader, or nil.
def answer(timeout_ms)
  var until = millis() + timeout_ms
  while true
    var left = until - millis()
    if left < 0 left = 0 end
    var f = next_frame(left)
    if f == nil return nil end
    if size(f[1]) == 8 && f[1][0] == 0x7A
      heard = f[0]
      return f[1]
    end
  end
end

def loader_error(d)
  var why = {0x02: 'address not allowed', 0x03: 'boot area', 0x04: 'unknown flash chip',
             0x05: 'erase failed', 0x06: 'programming failed', 0x07: 'read back wrong',
             0x08: 'needs erasing first', 0x0A: 'flash chip never finished'}.find(d[3], 'error ' + hex(d[3]))
  return f"loader command {hex(d[2])}: {why} at {hex(u32(d, 4))}"
end

# Ask the loader something. Every command here may safely be asked twice, so
# a lost question or answer only costs a repeat. A loader that is still
# waiting for data from an earlier try answers E_STATE once, then listens.
def ask(code, arg, n, timeout_ms, tries)
  for i: 1..tries
    var d = nil
    try
      tx(command(code, arg, n))
      d = answer(timeout_ms)
      while d != nil && d[1] != code + 0x40 && d[1] != R_ERROR d = answer(timeout_ms) end
    except 'flash_error' as e, m
      flash_log(f"sending failed: {m}")
      sleep_ms(200)
    end
    if d != nil && d[1] == code + 0x40 return d end
    if d != nil && d[3] != E_STATE raise 'loader_error', loader_error(d) end
  end
  raise 'loader_error', f"no answer from the loader (command {hex(code)})"
end

def crc_of(lo, hi)
  return u32(ask(C_CRC, lo, (hi - lo) / 256, 10000, 3), 2)
end

# ---- a car? ----------------------------------------------------------------

# In a car, a flash that stops half-way leaves a car that doesn't start, so
# whoever starts it must have said "car". The way to tell is the car's central
# module: we ask it for the VIN (which changes nothing). An ECU alone on the
# bench has no such neighbour, so it stays quiet. After a flash that was cut
# short the central module is still asleep and stays quiet too. That does no
# harm: the job itself is the same in both places.
# nodice/wican_link.py knows this message by its first words.
def stop_in_a_car()
  flash_phase('look for a car')
  for i: 1..3
    tx(bytes('CB50B9FB00000000'))
    var until = millis() + 500
    while millis() < until
      var f = flash_can_recv(until - millis() > 0 ? until - millis() : 0)
      if f == nil break end
      var d = f[1]
      if size(d) >= 3 && d[1] == 0x50 && (d[2] == 0xF9 || d[2] == 0x7F)
        fail('this ECU is in a car (the central module answered): nothing was changed')
      end
    end
  end
end

# ---- into the loader -------------------------------------------------------

# Put the whole car to sleep, on both buses like the wired tool. The engine bus
# gets the message every 5 ms. The body bus (pins 3 and 11) goes through the
# WiCAN's second CAN chip, which needs 0.25 to 0.6 s for each one. The engine
# bus goes first and wakes last: the body bus must never sleep alone, that
# left a warning light on in a real car. On the bench nobody answers there.
#
# After flash_commit() that chip is locked until this script has ended. So the
# car is woken by NoDiCE when it sees the end, and in any case by the
# WiCAN itself: nodice_wake.be, which looks at the file written here.
def body_send(frame)
  try
    return can_send('ms', TX_ID, frame.tohex(), false, true)
  except 'obd_error'
    return false            # still locked after an earlier run that was cut off
  end
end

def sleep_buses()
  flash_file_write(MARK, bytes('35'))
  var f = bytes('FF86000000000000'), missed = 0
  for i: 1..8
    var until = millis() + 250
    while millis() < until
      tx(f)
      sleep_ms(5)
    end
    if missed < 2
      if body_send(f) body_asleep = true else missed += 1 end
    end
  end
  if !body_asleep flash_log('only the engine bus is asleep: nobody answered on the body bus') end
end

# Only before flash_commit(). If the body bus doesn't take it, the file stays
# as it is and nodice_wake.be tries again.
def wake_buses()
  var ok = true, f = bytes('FFC8000000000000')
  if body_asleep
    ok = body_send(f)
    if ok body_send(f) end
  end
  tx(f)
  sleep_ms(50)
  if ok flash_file_write(MARK, bytes('30')) end
end

# Primary bootloader: send, then wait for an answer that starts with `want`.
def pbl(frame, want, tries, what)
  for i: 1..tries
    tx(frame)
    var until = millis() + 3000
    while millis() < until
      var d = answer(until - millis() > 0 ? until - millis() : 0)
      if d == nil break end
      if d[1 .. size(want)] == want return true end
    end
  end
  fail(f"the ECU did not answer: {what}")
end

def set_address(addr)
  pbl(command(0x9C, addr), bytes('9C'), 5, 'set address')
end

def hello(version)
  var d = ask(C_HELLO, nil, nil, 1000, 4)
  if d[2] != version fail(f"loader version {d[2]}, this job needs {version}") end
  ecu_id = heard
end

# The loader's first act is to repeat the start command. If that got lost and
# we ask again, the running loader says it doesn't know it: also good.
def start_loader()
  for i: 1..3
    tx(command(0xA0))
    var d = answer(1000)
    while d != nil && d[1] != 0xA0 && d[1] != R_ERROR d = answer(1000) end
    if d != nil return end
  end
  fail('the loader did not start')
end

def upload(ldr)
  var frames = read_file(data_at + ldr[4], ldr[3] * 8)
  for attempt: 1..3
    set_address(ldr[0])
    var i = 0
    while i < size(frames)
      tx(frames[i .. i + 7])
      i += 8
    end
    set_address(ldr[0])
    tx(command(0xB4, ldr[1]))
    var d = answer(3000)
    while d != nil && d[1] != 0xB1 d = answer(3000) end
    if d != nil && d[2] == ldr[2]
      set_address(ldr[0])
      start_loader()
      return
    end
    flash_log('the loader arrived damaged, sending it again')
  end
  fail('the ECU never got the loader whole')
end

def enter(man)
  flash_phase('start the bootloader')
  sleep_buses()
  # The bootloader answers C6. A loader still running from a try that was cut
  # short answers that it doesn't know the command: carry on with that one.
  for i: 1..3
    tx(command(0xC0))
    var d = answer(3000)
    while d != nil && d[1] != 0xC6 && !(d[1] == R_ERROR && (d[3] == E_STATE || d[3] == E_UNKNOWN))
      d = answer(3000)
    end
    if d != nil && d[1] != 0xC6 && stock(man)
      # NoDiCE's loader from an earlier try. Only a restart gets it out of the
      # way: the wake-up message does that.
      flash_log('another loader is still running: restarting the ECU')
      tx(bytes('FFC8000000000000'))
      sleep_ms(1000)
      for n: 1..200
        tx(bytes('FF86000000000000'))
        sleep_ms(5)
      end
    elif d != nil
      if d[1] == 0xC6
        flash_phase('send the loader')
        upload(man['loader'])
        if stock(man)
          ecu_id = heard
          return
        end
      else
        flash_log('the loader is still running from an earlier try')
      end
      hello(man['loader_version'])
      return
    end
  end
  fail('the ECU did not start its bootloader: check its power, switch it off for 30 seconds, try again')
end

# ---- planning --------------------------------------------------------------

def block_holding(blocks, addr)
  for blk: blocks
    if blk[0] <= addr && addr < blk[1] return blk end
  end
  fail(f"the 'software complete' marker is at {hex(addr)}, outside what this job may write")
end

def has(list, blk)
  for x: list
    if x[0] == blk[0] return true end
  end
  return false
end

# [blocks to write, marker blocks]: the second list is erased first and
# written last. The loader itself clears marker 1 before its first erase and
# marker 2 when 0x1E0000 is erased, so their blocks must be written again.
def plan(man)
  flash_phase('compare')
  var id = ask(C_IDENT, nil, nil, 3000, 3)
  if id[3] != 0x20 || id.get(4, -2) != 0x8835 fail('the ECU has another flash chip: not written') end
  var blocks = man['blocks'], differ = [], markers = [], n = 0
  for blk: blocks
    if crc_of(blk[0], blk[1]) != blk[2]
      if size(blk[3]) == 0 && protected(blk[0], blk[1])
        fail(f"the file is blank in the boot area ({hex(blk[0])}): nothing was written")
      end
      differ.push(blk)
    end
    n += 1
    flash_progress(n, size(blocks))
  end
  flash_log(f"{size(differ)} of {size(blocks)} blocks differ")
  if size(differ) == 0 return [[], []] end
  var m1 = u32(ask(C_PEEK, 0x7F8084, nil, 3000, 3), 2)
  var m2 = u32(ask(C_PEEK, 0x7F8088, nil, 3000, 3), 2)
  if m1 < FLASH_END markers.push(block_holding(blocks, m1)) end
  var wipes_m2 = false
  for blk: differ if blk[0] == 0x1E0000 wipes_m2 = true end end
  for blk: markers if blk[0] == 0x1E0000 wipes_m2 = true end end
  if wipes_m2 && m2 < FLASH_END
    var blk = block_holding(blocks, m2)
    if !has(markers, blk) markers.push(blk) end
  end
  var rest = []
  for blk: differ
    if !has(markers, blk) rest.push(blk) end
  end
  return [rest, markers]
end

# ---- writing ---------------------------------------------------------------

def check_stop()
  if flash_abort_requested()
    fail('stopped on request: the ECU is waiting in the loader. Keep it powered and start the job again')
  end
end

# 3 s of silence is a lost answer: the loader reports every half second.
def erase(blk)
  for i: 1..5
    var d = nil
    try
      tx(command(C_ERASE, blk[0]))
      d = answer(3000)
      while d != nil && !(d[1] == C_ERASE + 0x40 && d[2] != 1) && d[1] != R_ERROR d = answer(3000) end
    except 'flash_error' as e, m
      flash_log(f"sending failed: {m}")
      sleep_ms(200)
    end
    if d != nil && d[1] == C_ERASE + 0x40 return end
    if d != nil && d[3] != E_STATE raise 'loader_error', loader_error(d) end
  end
  raise 'loader_error', f"no answer while erasing {hex(blk[0])}"
end

# What the loader said about piece `n`: true = written, false = send it again.
def piece_ok(n, is_last)
  var d = answer(8000)
  var asked = false
  while true
    if d == nil
      if asked raise 'loader_error', 'the loader stopped answering' end
      # Its answer or our CRC frame got lost. Telling it to forget the piece
      # shows which one it is waiting for.
      asked = true
      tx(command(C_WBLOCK_RETRY))
      d = answer(8000)
      continue
    end
    if d[1] == C_WBLOCK_END + 0x40
      var at = d.get(2, -2)
      if at == n return d[4] == E_OK end
      if at == n + 1 && asked return true end       # it has this one already
      raise 'loader_error', 'the loader answered for another piece'
    end
    if d[1] == R_ERROR
      # After the last piece the loader is done writing and doesn't know the
      # question any more: it has it. (The block's CRC is checked anyway.)
      if asked && is_last && d[2] == C_WBLOCK_RETRY && d[3] == E_UNKNOWN return true end
      raise 'loader_error', loader_error(d)
    end
    d = answer(8000)
  end
end

def write_part(w)
  var len = w[1], off = data_at + w[2], pieces = (len + PIECE - 1) / PIECE
  ask(C_WRITE, w[0], len / 256, 3000, 4)
  for n: 0 .. pieces - 1
    check_stop()
    var here = n == pieces - 1 ? len - n * PIECE : PIECE
    var fbytes = ((here + PER_FRAME - 1) / PER_FRAME + 1) * 8
    var frames = read_file(off, fbytes)
    var ok = false
    for attempt: 1..SENDS
      try
        var i = 0
        while i < fbytes
          tx(frames[i .. i + 7])
          i += 8
        end
        ok = piece_ok(n, n == pieces - 1)
      except 'flash_error' as e, m
        flash_log(f"sending failed: {m}")
        sleep_ms(200)
        ok = piece_ok(n, n == pieces - 1)
      end
      if ok break end
      resends += 1
    end
    if !ok raise 'loader_error', f"the data for {hex(w[0] + n * PIECE)} kept arriving damaged" end
    off += fbytes
    done_bytes += here
    flash_progress(done_bytes, total_bytes)
    gc.collect()
  end
end

def write_block(blk)
  var before = done_bytes
  for attempt: 1..BLOCK_TRIES
    check_stop()
    try
      done_bytes = before
      erase(blk)
      for w: blk[3] write_part(w) end
      if crc_of(blk[0], blk[1]) == blk[2] return end
      flash_log(f"block {hex(blk[0])} does not match the file")
    except 'loader_error', 'flash_error' as e, m
      flash_log(f"block {hex(blk[0])}: {m}")
      sleep_ms(500)
    end
  end
  fail(f"block {hex(blk[0])} could not be written. Keep the ECU powered and start the job again")
end

def check_blocks(blocks, skip)
  for blk: blocks
    if !has(skip, blk) && crc_of(blk[0], blk[1]) != blk[2]
      fail(f"block {hex(blk[0])} does not match the file. Keep the ECU powered and start the job again")
    end
  end
end

def flash(man, rest, markers)
  for blk: rest + markers
    for w: blk[3] total_bytes += w[1] end
  end
  flash_commit('NoDiCE P1 ME9.0')
  committed = true
  if size(markers) + size(rest) > 0
    flash_state('loader')
    flash_phase('write')
    for blk: rest + markers
      if protected(blk[0], blk[1])
        ask(C_UNLOCK, 0x424F4F54, nil, 1000, 4)
        flash_log('boot area writes unlocked')
        break
      end
    end
    for blk: markers erase(blk) end
    for blk: rest
      flash_log(f"writing {hex(blk[0])}")
      write_block(blk)
    end
    # Everything else must be right before the ECU is told it is complete.
    flash_phase('verify')
    check_blocks(man['blocks'], markers)
    flash_phase('finish')
    for blk: markers write_block(blk) end
    check_blocks(man['blocks'], [])
  end
  flash_state('untouched')      # the closest word for "has its own software"
  flash_log(f"done: every block matches the file ({resends} pieces sent again)")
end

# ---- Volvo's loader --------------------------------------------------------

# The same steps as the wired tool (nodice/protocols/d2/bootloader.py), which
# come from the loader's own code. It erases everything first, gives no answer
# to what it writes, and never says that erasing or writing went wrong: the
# sums at the end are the only proof. When its buffer (32 frames) is nearly
# full it says A9 01, and A9 00 when we may go on.

# The answer to B4: the sum of what lies between the address set with 9C and
# the one in the question. A sum over 0xFF goes on at 1 (0xFF counts as 0xFF).
def sum_answer(timeout_ms)
  var d = answer(timeout_ms)
  while d != nil && d[1] != 0xB1 d = answer(timeout_ms) end
  return d != nil ? d[2] : nil
end

def stock_erase(addr)
  set_address(addr)
  tx(command(0xF8))
  var begin = millis(), heard_at = begin
  while millis() - heard_at < 60000 && millis() - begin < 600000
    var d = answer(1000)
    if d == nil || d[1] != 0xF9 continue end
    if d[2] == 0x02 fail(f"the bootloader refused to erase at {hex(addr)}. Nothing was erased or written") end
    if d[2] == 0x00 return end
    heard_at = millis()             # F9 01: still erasing
  end
  fail('erasing did not finish. Keep the ECU powered and flash again')
end

# Sending drops what was received before it, so this looks before every frame.
def stock_wait()
  var f = next_frame(0), busy = 0
  while true
    if f == nil
      if busy == 0 || millis() - busy >= 5000 return end
    else
      var d = f[1]
      if size(d) >= 3 && d[0] == 0x7A && d[1] == 0xA9
        if d[2] == 0x02 fail('the bootloader refused to write: the flash is not erased. Flash again') end
        if d[2] == 0x01 busy = millis() end
        if d[2] == 0x00 return end
      end
    end
    f = next_frame(busy == 0 ? 0 : 1000)
  end
end

# `data` to `addr`. If a frame doesn't go out, nothing after it does either, so
# the same bytes can simply be sent once more from the start.
def stock_piece(addr, data, set_first)
  var n = size(data), f = bytes('7AAE000000000000')
  for attempt: 1..3
    try
      if set_first || attempt > 1 set_address(addr) end
      var i = 0
      while i < n
        var k = n - i
        if k >= 6
          f.setbytes(2, data, i, 6)
          k = 6
        else
          f = bytes('7A')
          f.add(0xA8 + k, 1)
          f .. data[i .. n - 1]
          f.resize(8)
        end
        stock_wait()
        tx(f)
        i += k
      end
      return
    except 'flash_error' as e, m
      flash_log(f"sending failed: {m}")
      resends += 1
      sleep_ms(200)
    end
  end
  fail('the ECU does not take the data any more. Keep it powered and flash again')
end

def flash_stock(man)
  for w: man['writes'] total_bytes += w[1] end
  flash_commit('NoDiCE P1 ME9.0')
  committed = true
  flash_state('loader')
  flash_phase('erase')
  stock_erase(man['erase'])
  flash_phase('write')
  for w: man['writes']
    var at = 0
    while at < w[1]
      check_stop()
      var n = w[1] - at > 4092 ? 4092 : w[1] - at        # whole frames and whole flash words
      stock_piece(w[0] + at, read_file(data_at + w[2] + at, n), at == 0)
      at += n
      done_bytes += n
      flash_progress(done_bytes, total_bytes)
      gc.collect()
    end
    stock_wait()
  end
  flash_phase('verify')
  for v: man['verify']
    var sum = nil
    for i: 1..2
      set_address(v[0])
      tx(command(0xB4, v[1]))
      sum = sum_answer(20000)
      if sum != nil break end
    end
    if sum != v[2]
      fail(f"{hex(v[0])}-{hex(v[1] - 1)} does not match the file. Keep the ECU powered and flash again")
    end
  end
  flash_state('untouched')      # the closest word for "has its own software"
  flash_log('done: written and verified')
end

# ---- reading ---------------------------------------------------------------

# Leave the loader's read mode. It says so once it has sent everything it had.
def stop_reading()
  tx(command(C_ABORT))
  var until = millis() + 500
  while millis() < until
    var d = answer(until - millis() > 0 ? until - millis() : 0)
    if d != nil && d[1] == C_ABORT + 0x40 return end
  end
end

# `n` bytes of the ECU's flash from `at` on. The WiCAN keeps 128 received frames for us
# and this many bytes are 111, so none gets lost however slow we are.
var READ_PIECE = 768
def read_piece(at, n)
  var count = (n + PER_FRAME - 1) / PER_FRAME
  for attempt: 1..SENDS
    var k = 0, ok = false, buf = bytes()
    try
      tx(command(C_READ, at, n / 256))
      while true
        var f = next_frame(1000)
        if f == nil break end
        var d = f[1]
        if size(d) != 8 continue end
        if d[0] == k % 0x70 && k < count
          buf .. d[1 .. 7]                          # adds to buf itself
          k += 1
        elif d[0] == 0x7A
          if d[1] == R_ERROR && d[2] == C_READ && d[3] != E_STATE raise 'loader_error', loader_error(d) end
          ok = d[1] == C_READ + 0x40 && k == count
          if d[1] == C_READ + 0x40 || d[1] == R_ERROR break end
        else
          break                    # one got lost
        end
      end
      stop_reading()
    except 'flash_error' as e, m
      flash_log(f"sending failed: {m}")
      sleep_ms(200)
      ok = false
    end
    if ok return buf.resize(n) end
    resends += 1
  end
  raise 'loader_error', f"no complete answer while reading {hex(at)}"
end

# Volvo's loader can't read, but it can add up: the sum up to a byte minus the
# sum before it is that byte. The same trick as the wired tool, one question for
# each byte. Two sums that are the same mean 0x00 or 0xFF, so then, and after
# an 0xFF, we start a new sum. `sure` does that for every byte. nil = the ECU
# went quiet or the sum over the whole piece is wrong.
def stock_sums(lo, hi, sure)
  var buf = bytes(), from = lo, total = 0, fresh = true, whole = 0, at = lo
  var set = command(0x9C), add = command(0xB4)
  while at < hi
    fresh = fresh || sure || at - from >= 0x100
    if fresh
      if sure
        set_address(at)
      else
        set.set(2, at, -4)
        tx(set)           # its echo may never come, only the sum matters
      end
      from = at
      total = 0
    end
    add.set(2, at + 1, -4)
    tx(add)
    var v = sum_answer(1000)
    if v == nil return nil end
    var b = v - total
    if b < 0 b += 0xFF end
    if b == 0 && total != 0
      fresh = true
      continue
    end
    buf.add(b, 1)
    whole += b
    if whole > 0xFF whole -= 0xFF end
    total = v
    fresh = b == 0xFF
    at += 1
  end
  set_address(lo)
  tx(command(0xB4, hi))
  return sum_answer(3000) == whole ? buf : nil
end

def stock_read(lo, n)
  for attempt: 1..4
    try
      var got = stock_sums(lo, lo + n, attempt > 2)
      if got != nil return got end
      flash_log(f"{hex(lo)} did not check out, reading it again")
    except 'flash_error' as e, m
      flash_log(f"sending failed: {m}")
      sleep_ms(200)
    end
    resends += 1
  end
  raise 'loader_error', f"no complete answer while reading {hex(lo)}"
end

# What NoDiCE checks each part against: with our own loader the CRC the ECU
# worked out, with Volvo's the two sums that job files have too.
def part_check(man, begin, stop, a, b)
  if stock(man) return format('%08X%08X', a, b) end
  return format('%08X', crc_of(begin, stop))
end

# The parts go to <out>.<first>, <first + 1>, ... A script may run for an hour
# at most, and reading with Volvo's loader can take longer. So in time it ends
# with '#more' and NoDiCE starts it again for the rest.
def read_regions(man)
  var regions = flash_param('regions'), out = flash_param('out')
  var part = flash_param('first'), max_ms = flash_param('max_ms')
  if part == nil part = 0 end
  var begun = millis(), longest = 0
  var step = stock(man) ? 4096 : READ_PIECE
  for r: regions total_bytes += r[1] - r[0] end
  flash_phase('read')
  for r: regions
    var at = r[0]
    while at < r[1]
      var stop = r[1] - at > PART ? at + PART : r[1], begin = at, buf = bytes()
      var t = millis(), a = 0, b = 0
      if max_ms != nil && longest > 0 && t - begun + longest > max_ms
        flash_log('#more')
        return
      end
      while at < stop
        var n = stop - at > step ? step : stop - at
        if stock(man)
          var got = stock_read(at, n)
          buf .. got
          while size(got) % 4 != 0 got.add(0, 1) end
          var i = 0
          while i < size(got)
            a = (a + got.get(i, -4)) & 0xFFFFFFFF
            b = (b + a) & 0xFFFFFFFF
            i += 4
          end
        else
          buf .. read_piece(at, n)
        end
        at += n
        done_bytes += n
        if size(buf) + step > 4096 || at == stop
          flash_file_write(f"{out}.{part}", buf, at - size(buf) > begin)
          buf = bytes()
          flash_progress(done_bytes, total_bytes)
          gc.collect()
        end
      end
      flash_log(f"#part {part} {part_check(man, begin, stop, a, b)}")
      part += 1
      if millis() - t >= longest longest = millis() - t + 1 end
    end
  end
end

def main()
  var mode = flash_param('mode')
  if mode == nil mode = 'compare' end
  if mode != 'compare' && mode != 'flash' && mode != 'read' fail('mode is compare, flash or read') end
  var where = flash_param('where')
  if mode == 'flash' && where != 'bench' && where != 'car'
    fail('say where the ECU is: where = bench or car')
  end
  flash_state('untouched')
  var man = load_job()
  var asleep = false        # wake only what we put to sleep
  try
    if mode == 'flash' && where == 'bench' stop_in_a_car() end
    asleep = true
    enter(man)
    if mode == 'read'
      read_regions(man)
      wake_buses()
      asleep = false
      flash_log(f"the ECU has been read ({resends} pieces asked for again)")
      flash_phase('done')
      return
    end
    if stock(man)
      if mode != 'flash' fail('this loader can only read and flash') end
      flash_stock(man)
      flash_phase('written')
      return
    end
    var p = plan(man)
    if mode == 'compare'
      for blk: p[0] + p[1] flash_log(f"would write {hex(blk[0])}") end
      wake_buses()
      flash_log('nothing was changed')
    else
      # Also when nothing differs: a run that commits and ends well is what
      # opens the WiCAN's lock after an earlier one that failed.
      flash(man, p[0], p[1])
      flash_phase('written')
      return
    end
  except .. as e, m
    if committed
      # Ending without an error is what opens the lock, and only then can the
      # car be woken. So a flash that failed says so with its phase.
      flash_log(size(str(m)) > 120 ? str(m)[0..119] : str(m))
      flash_phase('failed')
      return
    end
    if e != 'job_error' && e != 'loader_error' && e != 'flash_error' raise e, m end
    flash_log(m)
    if asleep
      try wake_buses() except .. end
    end
    raise 'job_error', m
  end
  flash_phase('done')
end

main()
