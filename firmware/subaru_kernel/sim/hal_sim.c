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

/* ---- flash write path (stubbed until the write step) -------------------- */

int      hal_flash_init(void) { return 1; }
void     hal_flash_unprotect(void) { }
uint32_t hal_flash_erase(uint32_t addr) { (void)addr; return 1; }
uint32_t hal_flash_write(uint32_t dest, const uint8_t *src, uint32_t len)
{
    (void)dest; (void)src; (void)len; return 1;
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
    kernel_main();
    return 0;
}
