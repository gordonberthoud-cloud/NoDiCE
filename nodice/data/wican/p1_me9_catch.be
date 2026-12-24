# NoDiCE: catch a Volvo P1 Bosch ME9.0 in its bootloader while its power comes on.
#
# After a loss of power the ECU listens for the sleep message (FF 86) for about
# 20 ms before it starts its software. This keeps sending it, and asks the
# bootloader (C0) now and then whether it's there. The wired tool does the same:
# catch_at_power_up() in nodice/protocols/d2/bootloader.py. Writes nothing to the ECU.
#
# Parameter: seconds. Ends with phase "caught" or "missed". After "caught" nothing
# may send the wake-up message, that would restart the ECU: so nodice_wake.be is
# told there is nothing to wake, and NoDiCE doesn't either.

var ID = 0x000FFFFE
var SLEEP = bytes('FF86000000000000')
var ASK = bytes('7AC0000000000000')

# With the ECU off there may be nobody to confirm a message: that's normal here.
def tx(f)
  try
    flash_can_send(ID, f, true)
    return true
  except 'flash_error'
    return false
  end
end

def caught()
  if !tx(ASK) return false end
  var until = millis() + 8              # less than the ECU's 20 ms
  while millis() < until
    var f = flash_can_recv(until - millis(), nil)
    if f == nil return false end
    if size(f[1]) == 8 && f[1][0] == 0x7A && f[1][1] == 0xC6 return true end
  end
  return false
end

# Each message on the body bus takes up to 0.6 s, too long while the ECU may be
# coming up. So that bus is told before and after, always after the engine bus:
# it must never sleep alone. On the bench nobody answers there.
def body_sleep()
  try
    for i: 1..2 can_send('ms', ID, SLEEP.tohex(), false, true) end
  except .. end
end

def main()
  try flash_file_write('/sd/nodice/asleep', bytes('30')) except .. end
  flash_phase('wait for power-up')
  for i: 1..5 tx(SLEEP) end
  body_sleep()
  var until = millis() + flash_param('seconds') * 1000
  while millis() < until
    for i: 1..20
      tx(SLEEP)
      sleep_ms(4)
    end
    if caught()
      body_sleep()
      flash_phase('caught')
      return
    end
  end
  flash_phase('missed')
end

main()
