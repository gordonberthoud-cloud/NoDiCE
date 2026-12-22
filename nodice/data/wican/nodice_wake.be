# NoDiCE: wake the car after a job, on both buses, also when the PC is gone.
#
# While p1_me9_flash.be writes an ECU, the WiCAN keeps the body bus (pins 3 and
# 11) locked, and only opens it once that script has ended. So the script can't
# wake that bus itself. A rule on the WiCAN runs this one every 10 seconds
# instead (nodice/wican_link.py sets it up). It can't start while another
# script runs or the lock is on, so it never disturbs a job.
#
# The file below holds the number of tries that are left: the flash script
# writes "5" just before it puts the buses to sleep, "0" means nothing to do.
# On the bench there is no body bus, so there it gives up after 5.

var MARK = '/sd/nodice/asleep'
var ID = 0x000FFFFE
var WAKE = 'FFC8000000000000'

def wake()
  var b = flash_file_read(MARK, 0, 1)
  if b == nil || size(b) != 1 || b[0] <= 0x30 || b[0] > 0x39 return end
  # The body bus first, so that it's never the only one asleep.
  var ok = can_send('ms', ID, WAKE, false, true)
  if ok can_send('ms', ID, WAKE, false, true) end
  ok = can_send('can', ID, WAKE, false, true) && ok
  var left = bytes()
  left.add(ok ? 0x30 : b[0] - 1, 1)
  flash_file_write(MARK, left)
end

wake()
