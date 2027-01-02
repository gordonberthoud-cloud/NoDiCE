/*
 * NoDiCE Subaru kernel -- hardware layer interface.
 *
 * The protocol code (kernel.c) only talks to the ECU through these calls, so
 * the SAME kernel.c runs on the real SH7058 (hal_sh7058.c -- see the README;
 * NOT written yet, as it needs the SH7058 hardware manual and a bench to
 * verify) and on the PC against a simulated chip (sim/hal_sim.c), which is
 * what the tests drive.
 *
 * Frames are raw 8-byte CAN payloads; the diagnostic ids (0x7E0 in, 0x7E8 out)
 * are handled outside this interface, so kernel.c is id-agnostic.
 */
#ifndef NODICE_SUBARU_HAL_H
#define NODICE_SUBARU_HAL_H

#include <stdint.h>

/* ---- CAN ---------------------------------------------------------------- */
/* Fill `out` with the next received 8-byte frame; return 1, or 0 if none. */
int  hal_can_rx(uint8_t out[8]);
/* Send one 8-byte frame (waits for the previous one to leave). */
void hal_can_tx(const uint8_t data[8]);

/* ---- housekeeping ------------------------------------------------------- */
void hal_kick_watchdog(void);
void hal_reset(void);                 /* never returns */

/* ---- memory (read path) ------------------------------------------------- */
/* Read one byte from any readable address (flash or RAM). */
uint8_t hal_read8(uint32_t addr);

/* ---- internal flash (write path; used by later steps) ------------------- */
/* True once the chip's built-in erase/write microcode is ready to use. */
int      hal_flash_init(void);
void     hal_flash_unprotect(void);   /* allow erase/write            */
void     hal_flash_protect(void);     /* forbid erase/write again     */
/* Erase the block that starts at `addr`; returns 0 on success. */
uint32_t hal_flash_erase(uint32_t addr);
/* Program `len` bytes (a multiple of 128) from `src` to flash `dest`;
   returns 0 on success. */
uint32_t hal_flash_write(uint32_t dest, const uint8_t *src, uint32_t len);

/* ---- external serial EEPROM (Microwire 93Cxx; clone path) --------------- */
/* Probe the traced wiring (this ECU: SCI3 + chip-select PJ2) with READS only.
   Returns 1 and sets *size_bytes (256 or 512) if a chip answers; 0 if none or
   the wiring for this ECU hasn't been traced (the caller then refuses -- it
   must NEVER drive an untraced pin on a live ECU). */
int      hal_eeprom_probe(uint16_t *size_bytes);
/* Read `len` bytes from byte address `addr`; returns 0 on success. */
uint32_t hal_eeprom_read(uint16_t addr, uint8_t *dst, uint16_t len);
/* Write `len` bytes to byte address `addr`, reading each back to verify;
   returns 0 on success, non-zero if a byte did not verify. */
uint32_t hal_eeprom_write(uint16_t addr, const uint8_t *src, uint16_t len);

#endif
