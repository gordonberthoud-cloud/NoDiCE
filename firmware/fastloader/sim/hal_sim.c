/*
 * NoDiCE fast loader -- pretend ECU for testing on a PC.
 *
 * Runs the real protocol code (src/loader.c) against a simulated 2 MB
 * M58BW016 flash chip and a simulated CAN controller. CAN frames are raw
 * 8-byte records: read from stdin (PC -> ECU), written to stdout (ECU -> PC).
 *
 * Environment:
 *   SIM_FLASH      file with the starting 2 MB flash contents (default: blank)
 *   SIM_FLASH_OUT  where the flash is saved when the ECU resets
 *   SIM_MARKER     address of the "software valid" marker (default 0x1FFFFC)
 *   SIM_CMF        file with what the CPU sees at 0x400000 (default: zeros)
 *   SIM_EEPROM     file with the 1 KB serial EEPROM (default: no chip there)
 *   SIM_IMMR       CPU ID register (default 0x36000802); 0x3500.... has the
 *                  EEPROM on chip select 2, the others on 0
 *   SIM_SPI_STUCK  1 = the serial bus never finishes a transfer
 *   SIM_MARKER2    address of the 0x1E0000 block's marker (default 0x1EFFFC)
 *   SIM_REORDER    1 = hand back buffered frames out of order (like the 13
 *                  receive buffers can on the real chip)
 *   SIM_DROP       drop the Nth frame the PC sends (once), to test resends
 *   SIM_ERASE_MS   how long a block erase takes (default 30)
 *   SIM_FAIL_PROGRAM  address whose programming fails (chip error)
 *   SIM_POWER_CUT  the power goes at the Nth change to the flash (a word
 *                  programmed or a block erased): that one doesn't happen
 */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "hal.h"
#include "protocol.h"

#define FLASH_SIZE  0x200000u
#define RAM_BASE    0x7F8000u
#define RAM_SIZE    0x8000u
#define CMF_BASE    0x400000u
#define CMF_SIZE    0x80000u
#define MAILBOXES   13

static uint8_t  flash[FLASH_SIZE];
static uint8_t  ram[RAM_SIZE];
static uint8_t  cmf[CMF_SIZE];

static uint8_t  box[MAILBOXES][8];
static int      full[MAILBOXES], queued, next_in, next_out;
static int      reorder;
static long     drop_at = -1, rx_count;
static uint32_t erase_ms = 30;
static long     fail_program = -1;
static long     power_cut = -1, changes;

static uint32_t erase_addr = 0xFFFFFFFFu;
static uint64_t erase_done_at;
static uint32_t state_status = 0x80;
static int      id_mode;

void loader_main(void);

static uint64_t now_us(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000u + (uint64_t)ts.tv_nsec / 1000u;
}

static void save_and_exit(int code)
{
    const char *out = getenv("SIM_FLASH_OUT");
    if (out) {
        FILE *f = fopen(out, "wb");
        if (f) { fwrite(flash, 1, FLASH_SIZE, f); fclose(f); }
    }
    exit(code);
}

static void put32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)(v >> 24); p[1] = (uint8_t)(v >> 16); p[2] = (uint8_t)(v >> 8); p[3] = (uint8_t)v;
}

/* ---- CAN ---------------------------------------------------------------- */

static int read_full(uint8_t *buf, int n)
{
    int got = 0;
    while (got < n) {
        ssize_t r = read(0, buf + got, (size_t)(n - got));
        if (r == 0) save_and_exit(0);            /* PC went away */
        if (r < 0) { if (errno == EINTR) continue; save_and_exit(1); }
        got += (int)r;
    }
    return got;
}

/* Move frames that have arrived into free mailboxes: the first free one, or
   any free one with SIM_REORDER. (A real overrun -- frames lost because all
   13 are full -- is simulated with SIM_DROP.) */
static void fill(int wait_ms)
{
    struct pollfd p = { 0, POLLIN, 0 };
    while (queued < MAILBOXES && poll(&p, 1, wait_ms) > 0 && (p.revents & (POLLIN | POLLHUP))) {
        uint8_t f[8];
        int at;
        read_full(f, 8);
        rx_count++;
        if (rx_count == drop_at) continue;
        at = reorder ? rand() % MAILBOXES : next_in;
        while (full[at]) at = (at + 1) % MAILBOXES;
        memcpy(box[at], f, 8);
        full[at] = 1;
        next_in = (at + 1) % MAILBOXES;
        queued++;
        wait_ms = 0;
    }
}

/* Read the mailboxes round-robin, like hal_mpc5xx.c: out of order when they
   were filled out of order, but every frame is read within one round. */
int hal_can_rx(uint8_t out[8])
{
    fill(queued == 0 ? 1 : 0);
    if (queued == 0) return 0;
    while (!full[next_out]) next_out = (next_out + 1) % MAILBOXES;
    memcpy(out, box[next_out], 8);
    full[next_out] = 0;
    next_out = (next_out + 1) % MAILBOXES;
    queued--;
    return 1;
}

void hal_can_tx(const uint8_t data[8])
{
    ssize_t w = write(1, data, 8);
    if (w != 8) save_and_exit(1);
}

void hal_start_frame(uint8_t out[8])
{
    static const uint8_t jump[8] = { 0x7A, 0xA0, 0, 0, 0, 0, 0, 0 };
    memcpy(out, jump, 8);
}

uint8_t hal_rx_buffers(void) { return MAILBOXES; }

/* ---- housekeeping ------------------------------------------------------- */

void hal_kick_watchdog(void) { }
uint32_t hal_ticks(void) { return (uint32_t)now_us(); }
uint32_t hal_ticks_per_ms(void) { return 1000u; }
void hal_reset(void) { save_and_exit(0); }

/* ---- memory ------------------------------------------------------------- */

static uint8_t *where(uint32_t addr)
{
    if (addr < FLASH_SIZE) return &flash[addr];
    if (addr >= CMF_BASE && addr < CMF_BASE + CMF_SIZE) return &cmf[addr - CMF_BASE];
    if (addr >= RAM_BASE && addr < RAM_BASE + RAM_SIZE) return &ram[addr - RAM_BASE];
    fprintf(stderr, "sim: read of unmapped address 0x%X (the real ECU could crash here)\n", addr);
    save_and_exit(3);
    return NULL;
}

static uint32_t erase_block_size(uint32_t a) { return a < FLASH_SMALL_END ? FLASH_SMALL : FLASH_BIG; }

static void finish_erase(void)
{
    if (erase_addr != 0xFFFFFFFFu && now_us() >= erase_done_at) {
        memset(&flash[erase_addr], 0xFF, erase_block_size(erase_addr));
        erase_addr = 0xFFFFFFFFu;
    }
}

uint8_t hal_read8(uint32_t addr) { finish_erase(); return *where(addr); }

uint32_t hal_read32(uint32_t addr)
{
    uint8_t *p;
    finish_erase();
    if (addr & 3) { fprintf(stderr, "sim: unaligned 32-bit read 0x%X\n", addr); save_and_exit(3); }
    p = where(addr);
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
}

/* ---- serial bus (QSMCM's QSPI) with a 95080 EEPROM on it ---------------- */
/* Written from the chip manuals, not from spi_eeprom.c: a wrong setup gives
   wrong data here too, and any write command to the chip ends the test. */

#define QS_BASE 0x705000u
static uint8_t  qs[0x200];
static uint8_t  ee[0x400];
static int      ee_there, spi_stuck, spif_seen;
static uint32_t immr = 0x36000802u;
static int      ee_pos, ee_cmd;         /* position in the current selection */
static uint32_t ee_addr;

static uint32_t q16(uint32_t off) { return ((uint32_t)qs[off] << 8) | qs[off + 1]; }
uint32_t hal_immr(void) { return immr; }

static uint8_t ee_byte(uint8_t in)
{
    uint8_t out = 0xFF;
    if (ee_pos == 0) {
        ee_cmd = in;
        if (in != 0x03 && in != 0x05) {
            fprintf(stderr, "sim: command 0x%02X sent to the EEPROM -- only reads are allowed\n", in);
            save_and_exit(6);
        }
    } else if (ee_cmd == 0x05) out = 0x00;
    else if (ee_pos == 1) ee_addr = (uint32_t)in << 8;
    else if (ee_pos == 2) ee_addr |= in;
    else out = ee[ee_addr++ & 0x3FFu];
    ee_pos++;
    return out;
}

static void run_queue(void)
{
    uint32_t i = q16(0x1C) & 0x1Fu, last = (q16(0x1C) >> 8) & 0x1Fu, spcr0 = q16(0x18);
    uint32_t bits = (spcr0 >> 10) & 0xFu;
    /* pins to the QSPI and driven, master, clock mode 0, a sane clock */
    int wired = (qs[0x16] & 0x7B) == 0x7B && (qs[0x17] & 0x7E) == 0x7E
                && (spcr0 & 0xC300u) == 0x8000u && (spcr0 & 0xFFu) >= 6
                && (qs[0x15] & 0x78) == 0x78 && !(q16(0) & 0x8000u);
    ee_pos = 0;
    for (;; i = (i + 1) & 0x1F) {
        uint8_t cmd = qs[0x1C0 + i];
        uint32_t n = (cmd & 0x40) ? (bits ? bits : 16) : 8, tx = q16(0x180 + 2 * i), rx = 0xFFFF;
        if (wired && ee_there && (cmd & 0xFu) == (immr >> 16 == 0x3500u ? 2u : 0u)) {
            rx = 0;
            if (n == 16) rx = (uint32_t)ee_byte((uint8_t)(tx >> 8)) << 8;
            rx |= ee_byte((uint8_t)tx);
        }
        qs[0x140 + 2 * i] = (uint8_t)(rx >> 8); qs[0x141 + 2 * i] = (uint8_t)rx;
        if (!(cmd & 0x80)) ee_pos = 0;               /* deselected */
        if (i == last) break;
    }
    qs[0x1A] &= 0x7F;                                /* SPE clears itself */
    qs[0x1F] |= 0x80; spif_seen = 0;
}

static uint32_t qs_off(uint32_t addr, uint32_t n)
{
    if (addr < QS_BASE || addr + n > QS_BASE + sizeof qs || (n == 2 && (addr & 1))) {
        fprintf(stderr, "sim: register 0x%X isn't on the serial bus module\n", addr);
        save_and_exit(3);
    }
    return addr - QS_BASE;
}

uint8_t hal_io_read8(uint32_t addr)
{
    uint32_t o = qs_off(addr, 1);
    if (o == 0x1F && (qs[o] & 0x80)) spif_seen = 1;
    return qs[o];
}

uint16_t hal_io_read16(uint32_t addr)
{
    uint16_t hi = hal_io_read8(addr);
    qs_off(addr, 2);
    return (uint16_t)((hi << 8) | hal_io_read8(addr + 1));
}

void hal_io_write8(uint32_t addr, uint8_t v)
{
    uint32_t o = qs_off(addr, 1);
    if (o == 0x1F) { if (!(v & 0x80) && spif_seen) qs[o] = 0; return; }
    qs[o] = v;
}

void hal_io_write16(uint32_t addr, uint16_t v)
{
    uint32_t o = qs_off(addr, 2);
    hal_io_write8(addr, (uint8_t)(v >> 8));
    hal_io_write8(addr + 1, (uint8_t)v);
    if (o == 0x1A && (v & 0x8000u) && !spi_stuck) run_queue();
}

/* ---- flash -------------------------------------------------------------- */

uint8_t hal_flash_type(void) { return ram[0x0C]; }

static int unprotected;
void hal_flash_unprotect(void) { unprotected = 1; }

/* The real ECU: any store to the flash while BR0's write protect is on is a
   bus error, and the ECU resets (seen on the car 2026-12-21). */
static void store_guard(const char *what)
{
    if (unprotected) return;
    fprintf(stderr, "sim: %s stored to write-protected flash -- the real ECU resets here\n", what);
    exit(4);                      /* no save: the loader is gone, nothing answers */
}

static void change(void)
{
    if (++changes == power_cut) save_and_exit(5);
}

void hal_flash_identify(uint32_t *mfr, uint32_t *dev)
{
    store_guard("identify");
    *mfr = FLASH_MFR_ST;
    *dev = FLASH_DEV_BW016;
}

void hal_flash_erase_start(uint32_t addr)
{
    store_guard("erase");
    if (addr >= FLASH_SIZE) { state_status = 0x80 | 0x20; return; }
    change();
    addr &= ~(erase_block_size(addr) - 1);
    erase_addr = addr;
    erase_done_at = now_us() + (uint64_t)erase_ms * 1000u;
    state_status = 0;
}

void hal_flash_program_start(uint32_t addr, uint32_t word)
{
    uint8_t w[4];
    int i;
    store_guard("program");
    if ((long)addr == fail_program) { state_status = 0x80 | 0x10; return; }
    change();
    put32(w, word);
    for (i = 0; i < 4; i++) flash[addr + (uint32_t)i] &= w[i];       /* only 1 -> 0 */
    state_status = 0x80;
}

uint32_t hal_flash_status(uint32_t addr)
{
    (void)addr;
    finish_erase();
    if (erase_addr != 0xFFFFFFFFu) return 0;          /* still busy */
    if (state_status == 0) state_status = 0x80;
    return state_status;
}

void hal_flash_read_mode(uint32_t addr) { (void)addr; store_guard("read mode"); state_status = 0x80; id_mode = 0; }

/* ---- start -------------------------------------------------------------- */

int main(void)
{
    const char *path = getenv("SIM_FLASH");
    const char *s;
    uint32_t marker = 0x1FFFFCu, marker2 = 0x1EFFFCu;
    memset(flash, 0xFF, sizeof flash);
    memset(cmf, 0x00, sizeof cmf);
    if (path) {
        FILE *f = fopen(path, "rb");
        if (!f) { perror(path); return 2; }
        if (fread(flash, 1, FLASH_SIZE, f) == 0) { fclose(f); return 2; }
        fclose(f);
    }
    if ((s = getenv("SIM_CMF"))) {
        FILE *f = fopen(s, "rb");
        if (!f) { perror(s); return 2; }
        if (fread(cmf, 1, CMF_SIZE, f) == 0) { fclose(f); return 2; }
        fclose(f);
    }
    if ((s = getenv("SIM_EEPROM"))) {
        FILE *f = fopen(s, "rb");
        if (!f) { perror(s); return 2; }
        ee_there = fread(ee, 1, sizeof ee, f) == sizeof ee;
        fclose(f);
    }
    if ((s = getenv("SIM_IMMR"))) immr = (uint32_t)strtoul(s, NULL, 0);
    if ((s = getenv("SIM_SPI_STUCK"))) spi_stuck = atoi(s);
    memset(qs, 0xA5, 0x1A);                          /* leftovers, not a clean reset */
    memset(&qs[0x140], 0xA5, 0xA0);
    qs[0x1F] = 0x80;
    if ((s = getenv("SIM_MARKER"))) marker = (uint32_t)strtoul(s, NULL, 0);
    if ((s = getenv("SIM_MARKER2"))) marker2 = (uint32_t)strtoul(s, NULL, 0);
    if ((s = getenv("SIM_REORDER"))) reorder = atoi(s);
    if ((s = getenv("SIM_DROP"))) drop_at = atol(s);
    if ((s = getenv("SIM_ERASE_MS"))) erase_ms = (uint32_t)atoi(s);
    if ((s = getenv("SIM_FAIL_PROGRAM"))) fail_program = strtol(s, NULL, 0);
    if ((s = getenv("SIM_POWER_CUT"))) power_cut = atol(s);
    srand(1234);
    ram[0x0C] = FLASH_TYPE_ST32;                    /* PBL flash-type byte */
    put32(&ram[0x84], marker);                      /* PBL table +4 */
    put32(&ram[0x88], marker2);                     /* PBL table +8 */
    loader_main();
    return 0;
}
