/*
 * NoDiCE fast loader for the Bosch ME9.0 (Volvo P1) -- protocol logic.
 *
 * Runs from RAM in place of Volvo's secondary bootloader. Written from
 * scratch for NoDiCE; see protocol.h for the frame layout and
 * docs/fastloader.md for the design.
 *
 * Everything here is plain C on top of hal.h, so it is the SAME code that
 * runs in the pretend ECU on the PC (sim/) and on the real ECU.
 */
#include "hal.h"
#include "protocol.h"

/* ------------------------------------------------------------------------ */
/* small helpers                                                             */

static uint8_t  g_tx[8];
static uint8_t  g_rx[8];
static uint8_t  g_buf[FL_BLOCK];          /* one block of data            */
static uint8_t  g_have[(FL_BLOCK / FL_DATA_PER + 1 + 7) / 8];   /* frames received */

static uint8_t  g_boot_unlocked;
static uint8_t  g_flash_ready;            /* unprotected + identified     */
static uint8_t  g_marker_done;            /* marker 1 cleared this session */

static void zero(void *p, uint32_t n) { uint8_t *b = p; while (n--) *b++ = 0; }

static uint32_t be32(const uint8_t *p)
{
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
}

static void put32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)(v >> 24); p[1] = (uint8_t)(v >> 16); p[2] = (uint8_t)(v >> 8); p[3] = (uint8_t)v;
}

static void send(uint8_t code, uint8_t a, uint8_t b, uint8_t c, uint8_t d, uint8_t e, uint8_t f)
{
    g_tx[0] = FL_ID; g_tx[1] = code;
    g_tx[2] = a; g_tx[3] = b; g_tx[4] = c; g_tx[5] = d; g_tx[6] = e; g_tx[7] = f;
    hal_can_tx(g_tx);
}

static void send_error(uint8_t cmd, uint8_t err, uint32_t detail)
{
    g_tx[0] = FL_ID; g_tx[1] = R_ERROR; g_tx[2] = cmd; g_tx[3] = err;
    put32(&g_tx[4], detail);
    hal_can_tx(g_tx);
}

/* CRC-32 (the zip / Ethernet one), 4 bits at a time: tiny table, fast enough. */
static const uint32_t crc_nibble[16] = {
    0x00000000, 0x1DB71064, 0x3B6E20C8, 0x26D930AC, 0x76DC4190, 0x6B6B51F4, 0x4DB26158, 0x5005713C,
    0xEDB88320, 0xF00F9344, 0xD6D6A3E8, 0xCB61B38C, 0x9B64C2B0, 0x86D3D2D4, 0xA00AE278, 0xBDBDF21C,
};

static uint32_t crc_add(uint32_t crc, uint8_t b)
{
    crc ^= b;
    crc = (crc >> 4) ^ crc_nibble[crc & 15];
    crc = (crc >> 4) ^ crc_nibble[crc & 15];
    return crc;
}

/* ------------------------------------------------------------------------ */
/* address rules                                                             */

static int readable(uint32_t addr, uint32_t len)
{
    uint32_t end = addr + len;
    if (end < addr) return 0;
    if (end <= FLASH_END) return 1;                                   /* external flash */
    if (addr >= 0x400000u && end <= 0x480000u) return 1;              /* internal flash */
    if (addr >= 0x7F8000u && end <= 0x800000u) return 1;              /* internal RAM   */
    return 0;
}

static int protected_area(uint32_t addr, uint32_t len)
{
    uint32_t end = addr + len;
    if (addr < BOOT_END) return 1;
    if (addr < DRIVER_END && end > DRIVER_START) return 1;
    return 0;
}

static uint32_t block_size(uint32_t addr)
{
    return addr < FLASH_SMALL_END ? FLASH_SMALL : FLASH_BIG;
}

static int block_start(uint32_t addr)
{
    return addr < FLASH_END && (addr & (block_size(addr) - 1)) == 0;
}

/* Check a write/erase target. Returns E_OK or an error code. */
static uint8_t check_writable(uint32_t addr, uint32_t len)
{
    if (len == 0 || addr >= FLASH_END || len > FLASH_END - addr) return E_RANGE;
    if (protected_area(addr, len) && !g_boot_unlocked) return E_LOCKED;
    return E_OK;
}

/* ------------------------------------------------------------------------ */
/* flash                                                                     */

#define SR_READY   0x80u
#define SR_ERRORS  0x3Au     /* erase / program / Vpp / protect errors */

/* Wait for the chip; returns the status register, or 0xFFFFFFFF on timeout. */
static uint32_t flash_wait(uint32_t addr, uint32_t max_ms, int keepalive)
{
    uint32_t t0 = hal_ticks(), last = t0, per_ms = hal_ticks_per_ms();
    for (;;) {
        uint32_t sr = hal_flash_status(addr);
        hal_kick_watchdog();
        if (sr & SR_READY) return sr & 0xFFu;
        uint32_t now = hal_ticks();
        if (keepalive && now - last > 500u * per_ms) {
            send(R(C_ERASE), 1, 0, 0, 0, 0, 0);
            last = now;
        }
        if (now - t0 > max_ms * per_ms) return 0xFFFFFFFFu;
    }
}

/* Make sure we can write: right chip, write protection off. */
static uint8_t flash_prepare(void)
{
    uint32_t mfr, dev;
    if (g_flash_ready) return E_OK;
    if (hal_flash_type() != FLASH_TYPE_ST32) return E_CHIP;
    /* Write protection off FIRST, as Volvo's loader does (0x7F8548 before
       0x7F9F28): asking the chip for its ID is a store to the flash, and a
       store while BR0's write protect is on is a bus error that resets the
       ECU. (Found on the car 2026-12-21: Compare died at IDENT.) */
    hal_flash_unprotect();
    hal_flash_identify(&mfr, &dev);
    if ((mfr & 0xFFu) != FLASH_MFR_ST || (dev & 0xFFFFu) != FLASH_DEV_BW016) return E_CHIP;
    g_flash_ready = 1;
    return E_OK;
}

/* Program one word that is known to need it. Returns E_OK or an error. */
static uint8_t program_word(uint32_t addr, uint32_t word)
{
    int tries;
    for (tries = 0; tries < 3; tries++) {
        uint32_t sr;
        hal_flash_program_start(addr, word);
        sr = flash_wait(addr, 50, 0);
        hal_flash_read_mode(addr);
        if (sr == 0xFFFFFFFFu) return E_TIMEOUT;
        if ((sr & SR_ERRORS) == 0) return E_OK;
    }
    return E_PROGRAM;
}

/* Clear one of the PBL's "software valid" markers (program it to 0), like
   Volvo's loader does before erasing, so an interrupted flash leaves the
   ECU waiting in its bootloader instead of running half-written software.
   Marker 1 goes before the first change of any kind, writes without an erase
   included. NoDiCE writes its block back last (finalize_plan). */
static uint8_t clear_marker(uint32_t table_offset)
{
    uint32_t where = hal_read32(PBL_TABLE + table_offset);
    if (where >= FLASH_END || (where & 3)) return E_OK;      /* no marker we know */
    if (hal_read32(where) == 0xFFFFFFFFu || hal_read32(where) == 0) return E_OK;
    return program_word(where, 0);
}

static uint8_t clear_marker_1(void)
{
    uint8_t err;
    if (g_marker_done) return E_OK;
    err = clear_marker(4);
    if (!err) g_marker_done = 1;
    return err;
}

static int is_blank(uint32_t addr, uint32_t len)
{
    uint32_t a;
    for (a = 0; a < len; a += 4) {
        if ((a & 0x3FFu) == 0) hal_kick_watchdog();
        if (hal_read32(addr + a) != 0xFFFFFFFFu) return 0;
    }
    return 1;
}

static void cmd_erase(uint32_t addr)
{
    uint8_t err;
    uint32_t size, sr;
    if (!block_start(addr)) { send_error(C_ERASE, E_ALIGN, addr); return; }
    size = block_size(addr);
    err = check_writable(addr, size);
    if (err) { send_error(C_ERASE, err, addr); return; }
    err = flash_prepare();
    if (err) { send_error(C_ERASE, err, addr); return; }
    if (is_blank(addr, size)) { send(R(C_ERASE), 3, 0, 0, 0, 0, 0); return; }

    send(R(C_ERASE), 1, 0, 0, 0, 0, 0);
    err = clear_marker_1();
    if (err) { send_error(C_ERASE, err, hal_read32(PBL_TABLE + 4)); return; }
    if (addr == 0x1E0000u) {
        err = clear_marker(8);
        if (err) { send_error(C_ERASE, err, hal_read32(PBL_TABLE + 8)); return; }
    }
    hal_flash_erase_start(addr);
    sr = flash_wait(addr, 20000, 1);
    hal_flash_read_mode(addr);
    if (sr == 0xFFFFFFFFu) { send_error(C_ERASE, E_TIMEOUT, addr); return; }
    if (sr & SR_ERRORS) { send_error(C_ERASE, E_ERASE, sr); return; }
    if (!is_blank(addr, size)) { send_error(C_ERASE, E_ERASE, 0xFFFFFFFFu); return; }
    send(R(C_ERASE), 0, 0, 0, 0, 0, 0);
}

/* Program g_buf[0..len) at addr and read it back. */
static uint8_t program_block(uint32_t addr, uint32_t len, uint32_t *bad)
{
    uint32_t i;
    for (i = 0; i < len; i += 4) {
        uint32_t want = be32(&g_buf[i]), have;
        hal_kick_watchdog();
        have = hal_read32(addr + i);
        if (have == want) continue;
        if ((have & want) != want) { *bad = addr + i; return E_NEEDS_ERASE; }
        if (program_word(addr + i, want) != E_OK) { *bad = addr + i; return E_PROGRAM; }
    }
    for (i = 0; i < len; i += 4) {
        if (hal_read32(addr + i) != be32(&g_buf[i])) { *bad = addr + i; return E_VERIFY; }
    }
    return E_OK;
}

/* ------------------------------------------------------------------------ */
/* commands                                                                  */

static uint32_t units(const uint8_t *p) { return (((uint32_t)p[0] << 8) | p[1]) * FL_UNIT; }

static void cmd_crc(uint32_t addr, uint32_t len)
{
    uint32_t crc = 0xFFFFFFFFu, i;
    if (len == 0 || !readable(addr, len)) { send_error(C_CRC, E_RANGE, addr); return; }
    for (i = 0; i < len; i++) {
        if ((i & 0xFFFu) == 0) hal_kick_watchdog();
        crc = crc_add(crc, hal_read8(addr + i));
    }
    g_tx[0] = FL_ID; g_tx[1] = R(C_CRC); put32(&g_tx[2], ~crc); g_tx[6] = 0; g_tx[7] = 0;
    hal_can_tx(g_tx);
}

/* Wait for the next frame, kicking the watchdog. */
static void wait_frame(void)
{
    while (!hal_can_rx(g_rx)) hal_kick_watchdog();
}

static void process(void);

static void cmd_read(uint32_t addr, uint32_t len)
{
    uint32_t done = 0, block = 0;
    int eeprom = addr >= EE_BASE && addr - EE_BASE < EE_SIZE && len <= EE_SIZE - (addr - EE_BASE);
    if (len == 0 || !(eeprom || readable(addr, len))) { send_error(C_READ, E_RANGE, addr); return; }
    while (done < len) {
        uint32_t n = len - done, i, crc = 0xFFFFFFFFu, frame = 0;
        if (n > FL_BLOCK) n = FL_BLOCK;
        if (eeprom && !eeprom_read(addr - EE_BASE + done, g_buf, n)) { send_error(C_READ, E_SPI, addr + done); return; }
        for (i = 0; i < n; i += FL_DATA_PER) {
            uint32_t k;
            g_tx[0] = (uint8_t)(frame % FL_SEQ_MOD);
            for (k = 0; k < FL_DATA_PER; k++) {
                uint8_t b = 0;
                if (i + k < n) { b = eeprom ? g_buf[i + k] : hal_read8(addr + done + i + k); crc = crc_add(crc, b); }
                g_tx[1 + k] = b;
            }
            hal_can_tx(g_tx);
            frame++;
            if ((frame & 63) == 0) hal_kick_watchdog();
        }
        g_tx[0] = FL_ID; g_tx[1] = R(C_READ);
        g_tx[2] = (uint8_t)(block >> 8); g_tx[3] = (uint8_t)block;
        put32(&g_tx[4], ~crc);
        hal_can_tx(g_tx);
        /* wait for the PC to say "next" or "again" */
        for (;;) {
            wait_frame();
            if (g_rx[0] != FL_ID) continue;
            if (g_rx[1] == C_READ_ACK && (((uint32_t)g_rx[2] << 8) | g_rx[3]) == (block & 0xFFFFu)) break;
            if (g_rx[1] == C_READ_ACK) continue;                 /* late duplicate */
            if (g_rx[1] == C_ABORT) { send(R(C_ABORT), 0, 0, 0, 0, 0, 0); return; }
            process();                                          /* anything else: leave */
            return;
        }
        if (g_rx[4]) { done += n; block++; }                     /* else: send it again */
    }
}

/* Which frame of the block a data frame's seq stands for, or -1. */
static int32_t frame_index(uint32_t lowest, uint32_t count, uint8_t seq)
{
    uint32_t idx = lowest + (uint32_t)((seq + FL_SEQ_MOD - (lowest % FL_SEQ_MOD)) % FL_SEQ_MOD);
    if (idx >= count || idx >= lowest + 48) return -1;
    return (int32_t)idx;
}

/* State of the block being received in write mode. */
static uint32_t w_count, w_got, w_lowest, w_n;

static void wblock_reset(void)
{
    w_got = 0; w_lowest = 0;
    zero(g_have, sizeof g_have);
}

static void wblock_data(const uint8_t *f)
{
    int32_t idx = frame_index(w_lowest, w_count, f[0]);
    uint32_t k;
    if (idx < 0 || (g_have[idx >> 3] & (1u << (idx & 7)))) return;
    g_have[idx >> 3] |= (uint8_t)(1u << (idx & 7));
    for (k = 0; k < FL_DATA_PER; k++) {
        uint32_t at = (uint32_t)idx * FL_DATA_PER + k;
        if (at < w_n) g_buf[at] = f[1 + k];
    }
    w_got++;
    while (w_lowest < w_count && (g_have[w_lowest >> 3] & (1u << (w_lowest & 7)))) w_lowest++;
}

static void cmd_write(uint32_t addr, uint32_t len)
{
    uint32_t done = 0, block = 0, bad = 0;
    uint8_t err, late[8];
    if ((addr & (FL_UNIT - 1)) != 0) { send_error(C_WRITE, E_ALIGN, addr); return; }
    err = check_writable(addr, len);
    if (!err) err = flash_prepare();
    if (err) { send_error(C_WRITE, err, addr); return; }
    send(R(C_WRITE), 0, 0, 0, 0, 0, 0);

    while (done < len) {
        uint32_t crc, want, i;
        w_n = len - done;
        if (w_n > FL_BLOCK) w_n = FL_BLOCK;
        w_count = (w_n + FL_DATA_PER - 1) / FL_DATA_PER;
        wblock_reset();
        for (;;) {
            wait_frame();
            if (g_rx[0] < FL_SEQ_MOD) { wblock_data(g_rx); continue; }
            if (g_rx[0] != FL_ID) continue;
            if (g_rx[1] == C_WBLOCK_END) {
                want = be32(&g_rx[2]);
                /* Frames sent before this one may still sit in other receive
                   buffers (they are not read back in arrival order): take them. */
                while (hal_can_rx(late)) if (late[0] < FL_SEQ_MOD) wblock_data(late);
                crc = 0xFFFFFFFFu;
                for (i = 0; i < w_n; i++) crc = crc_add(crc, g_buf[i]);
                if (w_got == w_count && ~crc == want) break;
                send(R(C_WBLOCK_END), (uint8_t)(block >> 8), (uint8_t)block, E_CRC, 0, 0, 0);
                wblock_reset();
                continue;
            }
            if (g_rx[1] == C_WBLOCK_RETRY) {
                send(R(C_WBLOCK_END), (uint8_t)(block >> 8), (uint8_t)block, E_CRC, 0, 0, 0);
                wblock_reset();
                continue;
            }
            if (g_rx[1] == C_ABORT) { send(R(C_ABORT), 0, 0, 0, 0, 0, 0); return; }
            send_error(C_WRITE, E_STATE, done);                  /* anything else: stop */
            return;
        }
        err = clear_marker_1();
        if (err) { send_error(C_WRITE, err, hal_read32(PBL_TABLE + 4)); return; }
        err = program_block(addr + done, w_n, &bad);
        if (err) { send_error(C_WRITE, err, bad); return; }
        send(R(C_WBLOCK_END), (uint8_t)(block >> 8), (uint8_t)block, E_OK, 0, 0, 0);
        done += w_n;
        block++;
    }
}

static void process(void)
{
    uint32_t a = be32(&g_rx[2]);
    if (g_rx[0] == 0xFF && g_rx[1] == 0xC8) hal_reset();       /* wake-up = leave loader */
    if (g_rx[0] != FL_ID) return;
    switch (g_rx[1]) {
    case C_HELLO:
        g_tx[0] = FL_ID; g_tx[1] = R(C_HELLO); g_tx[2] = FL_VERSION; g_tx[3] = hal_flash_type();
        g_tx[4] = hal_rx_buffers();
        { uint32_t t = hal_ticks(); g_tx[5] = (uint8_t)(t >> 16); g_tx[6] = (uint8_t)(t >> 8); g_tx[7] = (uint8_t)t; }
        hal_can_tx(g_tx);
        break;
    case C_PEEK:
        if ((a & 3) || !readable(a, 4)) { send_error(C_PEEK, E_RANGE, a); break; }
        g_tx[0] = FL_ID; g_tx[1] = R(C_PEEK); put32(&g_tx[2], hal_read32(a)); g_tx[6] = 0; g_tx[7] = 0;
        hal_can_tx(g_tx);
        break;
    case C_IDENT: {
        uint32_t mfr = 0, dev = 0;
        uint8_t t = hal_flash_type();
        if (t == FLASH_TYPE_ST32) {
            hal_flash_unprotect();          /* see flash_prepare(): never store while protected */
            hal_flash_identify(&mfr, &dev);
        }
        send(R(C_IDENT), 0, (uint8_t)mfr, (uint8_t)(dev >> 8), (uint8_t)dev, t, 0);
        break;
    }
    case C_EEPROM: {
        uint8_t sr = 0;
        if (!eeprom_status(&sr)) { send_error(C_EEPROM, E_SPI, hal_immr()); break; }
        g_tx[0] = FL_ID; g_tx[1] = R(C_EEPROM); put32(&g_tx[2], hal_immr());
        g_tx[6] = eeprom_select(); g_tx[7] = sr;
        hal_can_tx(g_tx);
        break;
    }
    case C_READ:   cmd_read(a, units(&g_rx[6])); break;
    case C_CRC:    cmd_crc(a, units(&g_rx[6])); break;
    case C_ERASE:  cmd_erase(a); break;
    case C_WRITE:  cmd_write(a, units(&g_rx[6])); break;
    case C_UNLOCK_BOOT:
        if (g_rx[2] == 'B' && g_rx[3] == 'O' && g_rx[4] == 'O' && g_rx[5] == 'T') {
            g_boot_unlocked = 1;
            send(R(C_UNLOCK_BOOT), 0, 0, 0, 0, 0, 0);
        } else {
            send_error(C_UNLOCK_BOOT, E_STATE, 0);
        }
        break;
    case C_RESET:
        if (g_rx[2] == 'R' && g_rx[3] == 'S' && g_rx[4] == 'T') hal_reset();
        send_error(C_RESET, E_STATE, 0);
        break;
    case C_ABORT:
    case C_READ_ACK:
        send(R(C_ABORT), 0, 0, 0, 0, 0, 0);
        break;
    default:
        send_error(g_rx[1], E_UNKNOWN, 0);
        break;
    }
}

/* Called from start.S once the PBL has jumped to us. Never returns. */
void loader_main(void)
{
    uint8_t first[8];
    g_boot_unlocked = 0;
    g_flash_ready = 0;
    g_marker_done = 0;
    hal_kick_watchdog();
    hal_start_frame(first);          /* answer the PBL's jump command like Volvo's loader */
    hal_can_tx(first);
    for (;;) {
        wait_frame();
        process();
    }
}
