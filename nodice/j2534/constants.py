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
# "PS" = pin-select variants some adapters expose; kept for completeness.
CAN_PS = 0x00008004
ISO15765_PS = 0x00008006
ISO14230_PS = 0x00008004  # placeholder; refine when a KWP car is tested

# ---- Connect / TxFlags -------------------------------------------------------
CAN_29BIT_ID = 0x00000100   # use 29-bit (extended) CAN identifiers
ISO15765_FRAME_PAD = 0x00000040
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
DATA_RATE = 0x01
LOOPBACK = 0x03
BIT_SAMPLE_POINT = 0x13
SYNC_JUMP_WIDTH = 0x14
J1962_PINS = 0x1B

# Max payload bytes in a PASSTHRU_MSG (per the spec).
PASSTHRU_MSG_DATA_SIZE = 4128
