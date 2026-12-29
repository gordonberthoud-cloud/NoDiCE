/*
 * NoDiCE fast loader -- hardware layer interface.
 *
 * The protocol code (loader.c) only talks to the ECU through these calls, so
 * the same protocol code runs on the real ECU (hal_mpc5xx.c) and on the PC
 * against a pretend ECU (sim/hal_sim.c) for testing.
 */
#ifndef NODICE_HAL_H
#define NODICE_HAL_H

#include <stdint.h>

/* ---- CAN ---------------------------------------------------------------- */
/* Fill `out` with the next received 8-byte frame; return 1, or 0 if none. */
int  hal_can_rx(uint8_t out[8]);
/* Send one 8-byte frame (waits for the previous one to leave). */
void hal_can_tx(const uint8_t data[8]);
/* The frame that started us (the PBL's "jump" command), to echo it back. */
void hal_start_frame(uint8_t out[8]);
/* How many receive buffers are in use (1 = only the PBL's own). */
uint8_t hal_rx_buffers(void);

/* ---- housekeeping ------------------------------------------------------- */
void     hal_kick_watchdog(void);
uint32_t hal_ticks(void);            /* free-running time base */
uint32_t hal_ticks_per_ms(void);
void     hal_reset(void);            /* never returns */

/* ---- memory ------------------------------------------------------------- */
uint8_t  hal_read8(uint32_t addr);   /* any readable address */
uint32_t hal_read32(uint32_t addr);  /* 4-byte aligned */

/* ---- the CPU's own registers (the serial bus the EEPROM is on) ----------- */
uint8_t  hal_io_read8(uint32_t addr);
uint16_t hal_io_read16(uint32_t addr);
void     hal_io_write8(uint32_t addr, uint8_t v);
void     hal_io_write16(uint32_t addr, uint16_t v);
uint32_t hal_immr(void);             /* CPU part number (top byte) and mask */

/* ---- external flash (ST M58BW016, 32-bit wide, Intel-style commands) ---- */
/* Returns the PBL's flash-type byte (4 = ST x32, the only one we write). */
uint8_t  hal_flash_type(void);
/* Read manufacturer + device code. */
void     hal_flash_identify(uint32_t *mfr, uint32_t *dev);
/* One-time setup before erasing/programming (write-protect off etc.). */
void     hal_flash_unprotect(void);
/* Start erasing the block at addr. */
void     hal_flash_erase_start(uint32_t addr);
/* Program one 32-bit word (start only). */
void     hal_flash_program_start(uint32_t addr, uint32_t word);
/* Read the status register at addr (chip in status mode after a command). */
uint32_t hal_flash_status(uint32_t addr);
/* Clear status + back to read-array mode. */
void     hal_flash_read_mode(uint32_t addr);

#endif
