# Changelog

## v0.9.0 — 2013 Subaru WRX (AE5L600L) support

New **Subaru** platform for the 2013 WRX (Denso SH7058, CAN). Nothing on any
other platform changes. Everything here has been proven only against a
simulated ECU and, for the kernel's CAN path, an emulated SH-2 CPU — it has
**not** been run on a real car, so the platform shows the standard never-tested
warning.

### The four steps
- **Clone an ECU.** Read and write the external EEPROM (immobiliser / VIN /
  adaptation) as well as the flash, and a Clone-to-spare that copies both to a
  spare ECU and verifies them, saving the spare's own EEPROM first. EEPROM
  access is allowed only on an ECU whose EEPROM wiring NoDiCE recognises in that
  ECU's own flash (the traced SCI3 + chip-select PJ2 driver); an unrecognised
  ECU is refused rather than probed.
- **Log the current tune.** Standard Subaru SSM channels plus an extended RAM
  channel set for AE5L600L, including the instant knock-retard channel. The
  extended channels turn on only when the ROM answers direct RAM reads and its
  code matches the traced AE5L600L labels; otherwise they stay off with the
  reason shown, so a wrong-version reading is never presented as real.
- **Flash stock.** Identify reports whether a matching stock file is on record
  and warns for AE5L700L (not yet traced).
- **Flash your own tune.** The SH7058 checksum table is corrected on every write
  (the file on disk is left unchanged); only changed blocks are written and
  verified; an interrupted flash stays recoverable, with a Wait-for-power-up
  rescue.

### Safety
- Our own SH7058 reflash kernel (no third-party code shipped).
- Flash writes in an order that leaves the ECU recoverable after a power loss;
  the ECU's own refusal at 14 V+ / under 10 V is reported in plain words.

### Known limits
- Never run on a real car — do each step's first run on the bench or a spare.
- EEPROM low-level timing is from the chip-family datasheet, not yet
  bench-confirmed.
- Only AE5L500L and AE5L600L are traced; other versions are refused until traced.
- No tool yet to add the SSM read-addresses patch to a ROM (planned follow-up).
