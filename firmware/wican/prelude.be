# The WiCAN Pro's functions for tests, on top of _host() (see berry_host.c).
# tests/wican_host.py does the work; this only carries the values across.
import json as _json
def _call(name, args)
  var r = _json.load(_host(_json.dump([name] + args)))
  if r.find('raise') != nil raise r['raise'], r['msg'] end
  return r.find('v')
end
def flash_can_send(id, b, ext) return _call('flash_can_send', [id, b.tohex(), ext == true]) end
def flash_can_recv(ms, ids)
  var r = _call('flash_can_recv', [ms, ids])
  return r == nil ? nil : [r[0], bytes(r[1])]
end
def can_send(bus, id, hex, wake, ext) return _call('can_send', [bus, id, hex, wake == true, ext == true]) end
def flash_file_size(p) return _call('flash_file_size', [p]) end
def flash_file_read(p, off, n)
  var r = _call('flash_file_read', [p, off, n])
  return r == nil ? nil : bytes(r)
end
def flash_file_write(p, b, append) return _call('flash_file_write', [p, b.tohex(), append == true]) end
def flash_commit(label) return _call('flash_commit', [label]) end
def flash_abort_requested() return _call('flash_abort_requested', []) end
def flash_state(s) return _call('flash_state', [s]) end
def flash_phase(s) return _call('flash_phase', [s]) end
def flash_progress(a, b) return _call('flash_progress', [a, b]) end
def flash_log(s) return _call('flash_log', [s]) end
def flash_param(s) return _call('flash_param', [s]) end
def flash_micros() return _call('flash_micros', []) end
def millis() return _call('millis', []) end
def sleep_ms(n) return _call('sleep_ms', [n]) end
