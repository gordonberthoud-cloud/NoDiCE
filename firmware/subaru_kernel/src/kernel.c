/*
 * NoDiCE Subaru reflashing kernel (Denso SH7058) -- protocol logic.
 *
 * Runs from RAM at 0xFFFF3000 after the stock boot loader's RequestDownload
 * puts it there and starts it. Written from scratch for NoDiCE; see
 * protocol.h for the frame layout.
 *
 * This is the SAME code that runs in the pretend ECU on the PC (sim/) and on
 * the real chip; everything hardware-specific is behind hal.h.
 *
 * STEP 1 (this file today): the READ path -- kernel ID, read area, CRC-32 --
 * with full ISO-TP both ways, tested against the simulated chip. Erase and
 * write (the K_FLASH_* commands) are reserved in the protocol and come next:
 * the real-chip HAL (hal_sh7058.c) already implements hal_flash_*, they just
 * are not wired to a kernel command here yet.
 */
#include "hal.h"
#include "protocol.h"

/* ---- ISO-TP ------------------------------------------------------------- */
/* Single command messages in (<= 7 bytes = one frame; longer = first frame +
 * consecutive frames, which we flow-control), and replies out (single frame
 * or first + consecutive frames honouring the tester's flow control). */

#define PCI_SF 0x0
#define PCI_FF 0x1
#define PCI_CF 0x2
#define PCI_FC 0x3

static uint8_t g_msg[4096];        /* one assembled message (read replies fit) */

static void rx_blocking(uint8_t f[8])
{
    while (!hal_can_rx(f))
        hal_kick_watchdog();
}

/* Receive one ISO-TP message into g_msg; returns its length (0 on a bad
 * sequence, which the caller ignores). */
static uint32_t isotp_recv(void)
{
    uint8_t f[8];
    rx_blocking(f);
    uint8_t kind = f[0] >> 4;

    if (kind == PCI_SF) {
        uint32_t n = f[0] & 0x0F;
        for (uint32_t i = 0; i < n && i < sizeof g_msg; i++)
            g_msg[i] = f[1 + i];
        return n;
    }
    if (kind == PCI_FF) {
        uint32_t n = ((uint32_t)(f[0] & 0x0F) << 8) | f[1];
        if (n > sizeof g_msg)
            n = sizeof g_msg;
        uint32_t got = 0;
        for (uint32_t i = 0; i < 6 && got < n; i++)
            g_msg[got++] = f[2 + i];
        /* Flow control: clear to send, no block limit, no separation. */
        uint8_t fc[8] = { (PCI_FC << 4) | 0, 0, 0, 0, 0, 0, 0, 0 };
        hal_can_tx(fc);
        uint8_t seq = 1;
        while (got < n) {
            rx_blocking(f);
            if ((f[0] >> 4) != PCI_CF || (f[0] & 0x0F) != (seq & 0x0F))
                return 0;               /* out of order: give up on this one */
            for (uint32_t i = 0; i < 7 && got < n; i++)
                g_msg[got++] = f[1 + i];
            seq++;
            hal_kick_watchdog();
        }
        return n;
    }
    return 0;                           /* FC / CF with nothing pending: ignore */
}

/* Wait for the tester's flow control after we send a first frame. */
static void await_fc(void)
{
    uint8_t f[8];
    for (;;) {
        rx_blocking(f);
        if ((f[0] >> 4) == PCI_FC) {
            if ((f[0] & 0x0F) == 1)     /* WAIT: keep waiting */
                continue;
            return;                     /* CTS (or overflow, which we ignore) */
        }
    }
}

static void isotp_send(const uint8_t *data, uint32_t n)
{
    uint8_t f[8];
    uint32_t i;
    if (n <= 7) {
        for (i = 0; i < 8; i++)
            f[i] = 0;
        f[0] = (PCI_SF << 4) | (n & 0x0F);
        for (i = 0; i < n; i++)
            f[1 + i] = data[i];
        hal_can_tx(f);
        return;
    }
    f[0] = (PCI_FF << 4) | ((n >> 8) & 0x0F);
    f[1] = n & 0xFF;
    for (i = 0; i < 6; i++)
        f[2 + i] = data[i];
    hal_can_tx(f);
    await_fc();
    uint32_t sent = 6;
    uint8_t seq = 1;
    while (sent < n) {
        for (i = 0; i < 8; i++)
            f[i] = 0;
        f[0] = (PCI_CF << 4) | (seq & 0x0F);
        for (i = 0; i < 7 && sent < n; i++)
            f[1 + i] = data[sent++];
        hal_can_tx(f);
        seq++;
        hal_kick_watchdog();
    }
}

/* ---- helpers ------------------------------------------------------------ */

static uint32_t be32(const uint8_t *p)
{
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
}

/* CRC-32 (zlib / Ethernet), nibble table -- matches the PC side's zlib.crc32. */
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

static int readable(uint32_t addr, uint32_t len)
{
    uint32_t end = addr + len;
    if (end < addr)
        return 0;
    if (end <= FLASH_SIZE)
        return 1;                                   /* internal flash */
    if (addr >= RAM_BASE && end <= RAM_END)
        return 1;                                   /* on-chip RAM     */
    return 0;
}

/* ---- commands ----------------------------------------------------------- */

static uint8_t g_out[4096];

static void reply(uint8_t sub, const uint8_t *data, uint32_t n)
{
    g_out[0] = KERNEL_COMM_HI;
    g_out[1] = KERNEL_COMM_LO;
    g_out[2] = K_DONE(sub);
    for (uint32_t i = 0; i < n; i++)
        g_out[3 + i] = data[i];
    isotp_send(g_out, 3 + n);
}

static void refuse(uint8_t sub)
{
    uint8_t m[3] = { KERNEL_COMM_HI, KERNEL_COMM_LO, sub };
    isotp_send(m, 3);
}

static void cmd_read_area(const uint8_t *body)
{
    uint32_t addr = be32(&body[0]);
    uint32_t len = ((uint32_t)body[4] << 8) | body[5];
    if (len == 0 || len > sizeof g_out - 3 || !readable(addr, len)) {
        refuse(K_READ_AREA);
        return;
    }
    for (uint32_t i = 0; i < len; i++) {
        if ((i & 0x3FF) == 0)
            hal_kick_watchdog();
        g_out[3 + i] = hal_read8(addr + i);
    }
    g_out[0] = KERNEL_COMM_HI;
    g_out[1] = KERNEL_COMM_LO;
    g_out[2] = K_DONE(K_READ_AREA);
    isotp_send(g_out, 3 + len);
}

static void cmd_crc(const uint8_t *body)
{
    uint32_t addr = be32(&body[0]);
    uint32_t len = ((uint32_t)body[4] << 16) | ((uint32_t)body[5] << 8) | body[6];
    if (len == 0 || !readable(addr, len)) {
        refuse(K_CRC);
        return;
    }
    uint32_t crc = 0xFFFFFFFFu;
    for (uint32_t i = 0; i < len; i++) {
        if ((i & 0xFFF) == 0)
            hal_kick_watchdog();
        crc = crc_add(crc, hal_read8(addr + i));
    }
    crc = ~crc;
    uint8_t out[4] = { (uint8_t)(crc >> 24), (uint8_t)(crc >> 16), (uint8_t)(crc >> 8), (uint8_t)crc };
    reply(K_CRC, out, 4);
}

static void put_be32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)(v >> 24);
    p[1] = (uint8_t)(v >> 16);
    p[2] = (uint8_t)(v >> 8);
    p[3] = (uint8_t)v;
}

static void cmd_flash_enable(void)
{
    /* Ready the chip's erase/write microcode and unlock writing. */
    uint8_t status = hal_flash_init() ? 0 : 1;
    if (status == 0)
        hal_flash_unprotect();
    reply(K_FLASH_ENABLE, &status, 1);
}

static void cmd_erase(const uint8_t *body)
{
    uint32_t addr = be32(&body[0]);
    if (addr >= FLASH_SIZE) {
        refuse(K_ERASE);
        return;
    }
    uint32_t r = hal_flash_erase(addr);
    uint8_t out[4];
    put_be32(out, r);
    reply(K_ERASE, out, 4);                          /* r == 0 -> erased */
}

static void cmd_write(uint32_t n)
{
    /* g_msg = [BE EF 22] a3 a2 a1 a0 <data...> ; n is the whole message len. */
    if (n < 3 + 4 + 128) {                           /* need addr + >=1 block */
        refuse(K_WRITE_BUFFER);
        return;
    }
    uint32_t addr = be32(&g_msg[3]);
    uint32_t len = n - (3 + 4);
    if ((len & 0x7F) != 0 || addr + len > FLASH_SIZE) {
        refuse(K_WRITE_BUFFER);
        return;
    }
    uint32_t r = hal_flash_write(addr, &g_msg[3 + 4], len);
    uint8_t out[4];
    put_be32(out, r);
    reply(K_WRITE_BUFFER, out, 4);                   /* r == 0 -> written + verified */
}

static void cmd_eeprom_info(void)
{
    uint16_t size = 0;
    if (!hal_eeprom_probe(&size)) {      /* no chip / untraced wiring */
        refuse(K_EEPROM_INFO);
        return;
    }
    uint8_t out[3] = { 1, (uint8_t)(size >> 8), (uint8_t)size };
    reply(K_EEPROM_INFO, out, 3);
}

static void cmd_eeprom_read(const uint8_t *body)
{
    uint16_t size = 0;
    uint16_t addr = ((uint16_t)body[0] << 8) | body[1];
    uint16_t len = ((uint16_t)body[2] << 8) | body[3];
    if (len == 0 || len > sizeof g_out - 3 || !hal_eeprom_probe(&size)
        || (uint32_t)addr + len > size) {
        refuse(K_EEPROM_READ);
        return;
    }
    if (hal_eeprom_read(addr, &g_out[3], len) != 0) {
        refuse(K_EEPROM_READ);
        return;
    }
    g_out[0] = KERNEL_COMM_HI;
    g_out[1] = KERNEL_COMM_LO;
    g_out[2] = K_DONE(K_EEPROM_READ);
    isotp_send(g_out, 3 + len);
}

static void cmd_eeprom_write(uint32_t n)
{
    /* g_msg = [BE EF 32] a1 a0 <data...> */
    uint16_t size = 0;
    if (n < 3 + 2 + 1 || !hal_eeprom_probe(&size)) {
        refuse(K_EEPROM_WRITE);
        return;
    }
    uint16_t addr = ((uint16_t)g_msg[3] << 8) | g_msg[4];
    uint32_t len = n - (3 + 2);
    if ((uint32_t)addr + len > size) {
        refuse(K_EEPROM_WRITE);
        return;
    }
    uint8_t r = hal_eeprom_write(addr, &g_msg[3 + 2], (uint16_t)len) ? 1 : 0;
    reply(K_EEPROM_WRITE, &r, 1);        /* r == 0 -> written + read-back verified */
}

static void process(uint32_t n)
{
    if (n < 3 || g_msg[0] != KERNEL_COMM_HI || g_msg[1] != KERNEL_COMM_LO)
        return;                                     /* not for us */
    uint8_t sub = g_msg[2];
    const uint8_t *body = &g_msg[3];
    switch (sub) {
    case K_ID: {
        static const uint8_t id[] = "NODICE-SUB1";
        reply(K_ID, id, sizeof id - 1);
        break;
    }
    case K_READ_AREA:
        cmd_read_area(body);
        break;
    case K_CRC:
        cmd_crc(body);
        break;
    case K_FLASH_ENABLE:
        cmd_flash_enable();
        break;
    case K_FLASH_DISABLE:
        hal_flash_protect();
        reply(K_FLASH_DISABLE, 0, 0);
        break;
    case K_ERASE:
        cmd_erase(body);
        break;
    case K_WRITE_BUFFER:
        cmd_write(n);
        break;
    case K_EEPROM_INFO:
        cmd_eeprom_info();
        break;
    case K_EEPROM_READ:
        cmd_eeprom_read(body);
        break;
    case K_EEPROM_WRITE:
        cmd_eeprom_write(n);
        break;
    default:
        refuse(sub);
        break;
    }
}

/* Entry point (the boot loader jumps here). Never returns. */
void kernel_main(void)
{
    hal_kick_watchdog();
    for (;;) {
        uint32_t n = isotp_recv();
        if (n)
            process(n);
    }
}
