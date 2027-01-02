/*
 * NoDiCE Subaru kernel -- pretend SH7058 for testing on a PC.
 *
 * Runs the real kernel code (src/kernel.c) against a simulated 1 MB internal
 * flash. CAN frames are raw 8-byte records: read from stdin (PC -> ECU),
 * written to stdout (ECU -> PC). The diagnostic ids (0x7E0 / 0x7E8) live in
 * the Python harness, not here.
 *
 * Environment:
 *   SIM_FLASH  file with the starting 1 MB flash contents (default: 0xFF)
 */
#define _POSIX_C_SOURCE 200809L
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "hal.h"
#include "protocol.h"

#define RAM_SIZE 0x10000u

static uint8_t flash[FLASH_SIZE];
static uint8_t ram[RAM_SIZE];           /* 0xFFFF0000.. (kernel + its buffers) */

void kernel_main(void);

/* ---- CAN over stdin/stdout --------------------------------------------- */

int hal_can_rx(uint8_t out[8])
{
    size_t got = 0;
    while (got < 8) {
        ssize_t r = read(STDIN_FILENO, out + got, 8 - got);
        if (r <= 0)
            exit(0);                    /* the PC closed the pipe: done */
        got += (size_t)r;
    }
    return 1;
}

void hal_can_tx(const uint8_t data[8])
{
    size_t put = 0;
    while (put < 8) {
        ssize_t w = write(STDOUT_FILENO, data + put, 8 - put);
        if (w <= 0)
            exit(0);
        put += (size_t)w;
    }
    fflush(stdout);
}

/* ---- housekeeping ------------------------------------------------------- */

void hal_kick_watchdog(void) { }

void hal_reset(void) { exit(0); }

/* ---- memory ------------------------------------------------------------- */

uint8_t hal_read8(uint32_t addr)
{
    if (addr < FLASH_SIZE)
        return flash[addr];
    if (addr >= RAM_BASE && (addr - RAM_BASE) < RAM_SIZE)
        return ram[addr - RAM_BASE];
    return 0xFF;
}

/* ---- flash write path (modelled so the kernel's write code is tested) ----
 * A simple, faithful model of SH7058 flash: erase sets a block to 0xFF; write
 * can only clear bits (0xFF -> value), 128 bytes at a time, and must have been
 * erased first. Matches the real chip closely enough to exercise kernel.c. */

static const uint32_t sim_fblocks[] = {
    0x00000000u, 0x00001000u, 0x00002000u, 0x00003000u,
    0x00004000u, 0x00005000u, 0x00006000u, 0x00007000u,
    0x00008000u, 0x00020000u, 0x00040000u, 0x00060000u,
    0x00080000u, 0x000A0000u, 0x000C0000u, 0x000E0000u,
    0x00100000u,
};
#define SIM_NBLOCKS (int)(sizeof sim_fblocks / sizeof sim_fblocks[0] - 1)

static int sim_reflash_enabled = 0;

int  hal_flash_init(void)      { return 1; }
void hal_flash_unprotect(void) { sim_reflash_enabled = 1; }
void hal_flash_protect(void)   { sim_reflash_enabled = 0; }

uint32_t hal_flash_erase(uint32_t addr)
{
    if (!sim_reflash_enabled)
        return 0x10;
    for (int i = 0; i < SIM_NBLOCKS; i++) {
        if (sim_fblocks[i] == addr) {
            for (uint32_t a = sim_fblocks[i]; a < sim_fblocks[i + 1]; a++)
                flash[a] = 0xFF;
            return 0;
        }
    }
    return 0x11;                         /* not a block boundary */
}

uint32_t hal_flash_write(uint32_t dest, const uint8_t *src, uint32_t len)
{
    if (!sim_reflash_enabled)           return 0x20;
    if ((dest & 0x7F) || (len & 0x7F))  return 0x21;
    if (dest + len > FLASH_SIZE)        return 0x22;
    for (uint32_t i = 0; i < len; i++) {
        if ((flash[dest + i] & src[i]) != src[i])
            return 0x23;                /* a bit needs setting: not erased */
        flash[dest + i] = src[i];
    }
    return 0;
}

/* ---- external serial EEPROM (Microwire 93Cxx) model --------------------
 * A simple byte array standing in for the 256/512-byte chip, so kernel.c's
 * EEPROM read/write/verify path is exercised. Env:
 *   SIM_EEPROM       starting contents (default 0xFF)
 *   SIM_EEPROM_SIZE  256 or 512 (default 512 = 93C66)
 *   SIM_EEPROM_NONE  if set, no chip answers (models an untraced wiring) */

static uint8_t eeprom[512];
static uint16_t eeprom_size = 512;
static int eeprom_present = 1;

int hal_eeprom_probe(uint16_t *size_bytes)
{
    if (!eeprom_present)
        return 0;
    if (size_bytes)
        *size_bytes = eeprom_size;
    return 1;
}

uint32_t hal_eeprom_read(uint16_t addr, uint8_t *dst, uint16_t len)
{
    if (!eeprom_present || (uint32_t)addr + len > eeprom_size)
        return 1;
    for (uint16_t i = 0; i < len; i++)
        dst[i] = eeprom[addr + i];
    return 0;
}

uint32_t hal_eeprom_write(uint16_t addr, const uint8_t *src, uint16_t len)
{
    if (!eeprom_present || (uint32_t)addr + len > eeprom_size)
        return 1;
    for (uint16_t i = 0; i < len; i++)
        eeprom[addr + i] = src[i];
    for (uint16_t i = 0; i < len; i++)     /* read back + verify, like the chip */
        if (eeprom[addr + i] != src[i])
            return 2;
    return 0;
}

/* ---- main --------------------------------------------------------------- */

int main(void)
{
    memset(flash, 0xFF, sizeof flash);
    memset(ram, 0, sizeof ram);
    const char *path = getenv("SIM_FLASH");
    if (path) {
        FILE *fh = fopen(path, "rb");
        if (fh) {
            if (fread(flash, 1, sizeof flash, fh) == 0 && ferror(fh)) {
                fclose(fh);
                return 1;
            }
            fclose(fh);
        }
    }
    memset(eeprom, 0xFF, sizeof eeprom);
    if (getenv("SIM_EEPROM_NONE"))
        eeprom_present = 0;
    const char *esz = getenv("SIM_EEPROM_SIZE");
    if (esz) {
        int v = atoi(esz);
        if (v == 256 || v == 512)
            eeprom_size = (uint16_t)v;
    }
    const char *epath = getenv("SIM_EEPROM");
    if (epath) {
        FILE *fh = fopen(epath, "rb");
        if (fh) {
            if (fread(eeprom, 1, eeprom_size, fh) == 0 && ferror(fh)) {
                fclose(fh);
                return 1;
            }
            fclose(fh);
        }
    }
    kernel_main();
    return 0;
}
