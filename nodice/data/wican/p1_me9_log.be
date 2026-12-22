# NoDiCE: log a Volvo P1 Bosch ME9.0 from a WiCAN Pro.
#
# The WiCAN asks the ECU for the values and stamps the time, so the wireless
# link only has to keep up on average. NoDiCE (nodice/wican_log.py) sends this
# text along when it starts the run: keep it under 8 KB without the comments.
#
# Parameters:
#   list     what to log, in hex: per label 3 bytes of address, 1 of length
#   size     how many bytes one sample is
#   minutes  how long to go on by itself; NoDiCE then starts it again
#
# Lines in the run's log:
#   ready    the ECU has taken the list
#   =...     a sample in base64: 4 bytes of time (ms), then the values
#   +...     the rest of a sample too long for one line
#   !...     a sample that failed, and why

import gc

var ids = nil             # the CAN ID the ECU answers with, once we know it

# Send one request and collect the answer, which repeats the request's first
# bytes (`echo`, the first of them + 0x40). Same rules as protocols/d2/request.py.
def ask(frame, echo)
  flash_can_send(0xFFFFE, frame, true)
  var until = millis() + 1000, out = nil
  while true
    var left = until - millis()
    var f = nil
    if left > 0 f = flash_can_recv(left, ids) end
    if f == nil raise 'log_error', 'no answer from the ECU' end
    var d = f[1]
    if size(d) != 8 continue end
    if out == nil
      if d[1] != 0x7A continue end
      if d[2] == 0x7F raise 'log_error', format('the ECU refused (0x%02X)', d[3]) end
      if d[2 .. 1 + size(echo)] != echo continue end
      ids = [f[0]]
      out = d[2 + size(echo) .. 7]
    else
      out += d[1 .. 7]
    end
    if d[0] & 0x40 return out end
    until = millis() + 1000
  end
end

def show(rec)
  var tag = '=', i = 0
  while i < size(rec)
    var j = i + 87 < size(rec) ? i + 87 : size(rec)
    flash_log(tag + rec[i .. j - 1].tob64())
    tag = '+'
    i = j
  end
end

def main()
  var list = bytes(flash_param('list')), n = flash_param('size')
  ask(bytes('CB7AAA0000000000'), bytes('EA00'))
  var i = 0
  while i < size(list)
    ask(bytes('CF7AAA50') + list[i .. i + 3], bytes('EA50'))
    i += 4
  end
  flash_log('ready')
  var at = millis(), stop = at + flash_param('minutes') * 60000, errors = 0, count = 0
  while millis() < stop
    try
      var d = ask(bytes('CD7AA6F000010000'), bytes('E6F000'))
      if size(d) < n raise 'log_error', 'the answer is too short' end
      var rec = bytes()
      rec.add(millis(), -4)
      show(rec + d[0 .. n - 1])
      errors = 0
    except 'log_error', 'flash_error' as e, m
      errors += 1
      flash_log('!' + m)
      if errors >= 10 raise 'log_error', m end
    end
    count += 1
    if count % 100 == 0 gc.collect() end
    at += 50
    var wait = at - millis()
    if wait > 0 sleep_ms(wait) else at = millis() end
  end
end

main()
