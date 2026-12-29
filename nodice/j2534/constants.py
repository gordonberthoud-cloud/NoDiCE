"""Constants from the J2534-1 v04.04 specification.

These are fixed numbers defined by the J2534 standard that every compliant
adapter understands. They are not our invention; they come from the spec and
match the values the old VolvoTools C++ code used.
"""

# ---- Protocol IDs (passed to PassThruConnect) --------------------------------
# The old tool uses raw CAN for the D2 protocol (P1/P2/P80 cars).
CAN = 0x05
ISO15765 = 0x06          # UDS runs on top of this (not used for P1)
ISO14230 = 0x04          # KWP
ISO9141 = 0x03
# "PS" = pin-switched variants (J2534-2): same protocol, but the OBD pins are
# chosen with the J1962_PINS config. The old tool used CAN_PS + J1962_PINS when
# it needed non-default CAN pins.
ISO14230_PS = 0x00008003
CAN_PS = 0x00008004
ISO15765_PS = 0x00008005
# J2534-2 extra physical channels (the device decides which pins: no J1962_PINS).
CAN_CH1 = 0x00009000
ISO15765_CH1 = 0x00009400

# ---- Connect / TxFlags -------------------------------------------------------
CAN_29BIT_ID = 0x00000100   # use 29-bit (extended) CAN identifiers
ISO15765_FRAME_PAD = 0x00000040
ISO9141_K_LINE_ONLY = 0x00001000   # K-line: use only the K wire (pin 7), not L
PHYSICAL_CHANNEL = 0x10000000

# ---- Return codes ------------------------------------------------------------
STATUS_NOERROR = 0x00
ERR_BUFFER_EMPTY = 0x10      # ReadMsgs: no message was waiting (normal)
ERR_TIMEOUT = 0x09

# ---- Filter types (PassThruStartMsgFilter) -----------------------------------
PASS_FILTER = 0x00000001
BLOCK_FILTER = 0x00000002
FLOW_CONTROL_FILTER = 0x00000003

# ---- Ioctl IDs ---------------------------------------------------------------
GET_CONFIG = 0x01
SET_CONFIG = 0x02
READ_VBATT = 0x03
CLEAR_TX_BUFFER = 0x07
CLEAR_RX_BUFFER = 0x08
CLEAR_MSG_FILTERS = 0x0A

# ---- SCONFIG parameter IDs (used with SET_CONFIG) ----------------------------
# Checked against the J2534 spec. Getting one wrong sends a DIFFERENT setting:
# 0x13 is TIDLE (a K-line timing value), which is why a CAN channel rejected
# "Invalid parameter 19:TIDLE" when BIT_SAMPLE_POINT was wrongly 0x13.
DATA_RATE = 0x01
LOOPBACK = 0x03
P4_MIN = 0x0C             # K-line only: pause between the bytes we send (x 0.5 ms)
W1 = 0x0E                 # K-line only: longest wait for an answer to a wake-up address, ms
TIDLE = 0x13              # K-line only -- never send on CAN
PARITY = 0x16             # K-line only
W0 = 0x19                 # K-line only: idle time before a wake-up address, ms
TINIL = 0x14              # K-line only
BIT_SAMPLE_POINT = 0x17   # CAN bit sample point, percent (old tool: 80 @ 500k)
SYNC_JUMP_WIDTH = 0x18
J1962_PINS = 0x00008001   # J2534-2: pin pair, high byte/low byte (only on *_PS protocols)

# Max payload bytes in a PASSTHRU_MSG (per the spec).
PASSTHRU_MSG_DATA_SIZE = 4128
