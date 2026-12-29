/*
 * NoDiCE fast loader -- hardware layer for the Bosch ME9.0 (MPC56x, Volvo P1).
 *
 * Register addresses are the ones Volvo's own loader uses on this ECU (the
 * chip's internal registers sit 0x400000 higher than the MPC56x manual's
 * defaults). See docs/fastloader.md.
 *
 *   TouCAN module      0x707080   (MB0 = transmit, MB1 = receive, set up by the PBL)
 *   software watchdog  0x6FC00E   (write 0x556C then 0xAA39)
 *   chip-select BR0    0x6FC100   (external flash, write-protect bit 0x100)
 *   external flash     0x000000   ST M58BW016, 32 bits wide
 *   QSPI (EEPROM)      0x705000   see spi_eeprom.c
 */
#include "hal.h"
#include "protocol.h"

#define REG16(a)   (*(volatile uint16_t *)(a))
#define REG32(a)   (*(volatile uint32_t *)(a))

#define CAN_BASE        0x707080u
#define CAN_MCR         REG16(CAN_BASE + 0x00)
#define CAN_TIMER       REG16(CAN_BASE + 0x0A)
#define CAN_IFLAG       REG16(CAN_BASE + 0x24)
#define MB(n)           (CAN_BASE + 0x80u + (uint32_t)(n) * 16u)
#define MB_CS(n)        REG16(MB(n) + 0x0)
#define MB_IDH(n)       REG16(MB(n) + 0x2)
#define MB_IDL(n)       REG16(MB(n) + 0x4)
#define MB_DATA(n)      ((volatile uint8_t *)(MB(n) + 0x6))

#define CODE(cs)        (((cs) >> 4) & 0xFu)
#define CODE_RX_EMPTY   0x4u
#define CODE_TX_IDLE    0x8u
#define CODE_TX_ONCE    0xCu

#define SWSR            REG16(0x6FC00Eu)
#define BR0             REG32(0x6FC100u)
#define PBL_FLASH_TYPE  (*(volatile uint8_t *)0x7F800Cu)

#define FLASH(a)        REG32(a)

#define RX_FIRST        1
#define RX_LAST_MAX     13          /* MB1..MB13 share the global receive mask */

static uint8_t  rx_last = RX_FIRST; /* highest receive buffer in use */
static uint8_t  rx_next = RX_FIRST;
static uint8_t  tx_pending;

static inline uint32_t mftb(void)
{
    uint32_t t;
    __asm__ volatile ("mftb %0" : "=r"(t));
    return t;
}

void hal_kick_watchdog(void)
{
    SWSR = 0x556C;
    SWSR = 0xAA39;
}

uint32_t hal_ticks(void) { return mftb(); }

/* The time base runs from the oscillator (a few MHz). Assume the fast end so
   every timeout is at least as long as asked for. */
uint32_t hal_ticks_per_ms(void) { return 5000u; }

/* More receive buffers, so frames that arrive back to back aren't lost.
   Only buffers the PBL left switched off are used; each gets MB1's ID. */
static void can_setup(void)
{
    uint16_t idh = MB_IDH(RX_FIRST), idl = MB_IDL(RX_FIRST);
    uint32_t n;
    rx_last = RX_FIRST;
    rx_next = RX_FIRST;
    for (n = RX_FIRST + 1; n <= RX_LAST_MAX; n++) {
        if (CODE(MB_CS(n)) != 0) break;            /* in use by the PBL: stop here */
        MB_IDH(n) = idh;
        MB_IDL(n) = idl;
        MB_CS(n) = (uint16_t)((CODE_RX_EMPTY << 4) | 8u);
        rx_last = (uint8_t)n;
    }
    (void)CAN_TIMER;
}

uint8_t hal_rx_buffers(void) { return (uint8_t)(rx_last - RX_FIRST + 1); }

void hal_start_frame(uint8_t out[8])
{
    volatile uint8_t *d = MB_DATA(RX_FIRST);
    int i;
    for (i = 0; i < 8; i++) out[i] = d[i];
    can_setup();
}

int hal_can_rx(uint8_t out[8])
{
    uint16_t flags = CAN_IFLAG;
    uint32_t k, count = (uint32_t)(rx_last - RX_FIRST + 1);
    for (k = 0; k < count; k++) {
        uint32_t n = rx_next + k;
        if (n > rx_last) n -= count;
        if (flags & (1u << n)) {
            uint16_t cs = MB_CS(n);                 /* reading locks the buffer */
            volatile uint8_t *d = MB_DATA(n);
            int i;
            for (i = 0; i < 8; i++) out[i] = d[i];
            CAN_IFLAG = (uint16_t)~(1u << n);       /* clear just this flag */
            MB_CS(n) = (uint16_t)((cs & 0x000Fu) | (CODE_RX_EMPTY << 4));
            (void)CAN_TIMER;                        /* unlock */
            rx_next = (uint8_t)(n + 1 > rx_last ? RX_FIRST : n + 1);
            return 1;
        }
    }
    return 0;
}

void hal_can_tx(const uint8_t data[8])
{
    volatile uint8_t *d = MB_DATA(0);
    uint16_t cs;
    int i;
    if (tx_pending) {                               /* wait for the last frame to leave */
        uint32_t t0 = mftb();
        while (!(CAN_IFLAG & 1u)) {
            hal_kick_watchdog();
            if (mftb() - t0 > 20u * 5000u) break;   /* ~20 ms: give up waiting */
        }
    }
    if (CAN_IFLAG & 1u) CAN_IFLAG = (uint16_t)~1u;
    cs = MB_CS(0);
    MB_CS(0) = (uint16_t)((cs & 0xFF00u) | (CODE_TX_IDLE << 4) | 8u);
    for (i = 0; i < 8; i++) d[i] = data[i];
    MB_CS(0) = (uint16_t)((cs & 0xFF00u) | (CODE_TX_ONCE << 4) | 8u);
    (void)CAN_TIMER;
    tx_pending = 1;
}

extern void hal_reset_asm(void);

void hal_reset(void)
{
    CAN_MCR = 0x8000;                               /* same as Volvo's loader */
    hal_reset_asm();
    for (;;) { }
}

uint8_t  hal_read8(uint32_t addr)  { return *(volatile uint8_t *)addr; }
uint32_t hal_read32(uint32_t addr) { return *(volatile uint32_t *)addr; }

uint8_t  hal_io_read8(uint32_t addr)               { return *(volatile uint8_t *)addr; }
uint16_t hal_io_read16(uint32_t addr)              { return REG16(addr); }
void     hal_io_write8(uint32_t addr, uint8_t v)   { *(volatile uint8_t *)addr = v; }
void     hal_io_write16(uint32_t addr, uint16_t v) { REG16(addr) = v; }

uint32_t hal_immr(void)
{
    uint32_t v;
    __asm__ volatile ("mfspr %0,638" : "=r"(v));
    return v;
}

uint8_t hal_flash_type(void) { return PBL_FLASH_TYPE; }

void hal_flash_identify(uint32_t *mfr, uint32_t *dev)
{
    FLASH(0) = 0x90;
    *mfr = FLASH(0);
    *dev = FLASH(4);
    FLASH(0) = 0xFF;
}

/* As Volvo's loader does before erasing: clear the chip-select's write
   protect, then (ST chip) put the flash in asynchronous mode. */
void hal_flash_unprotect(void)
{
    volatile uint32_t n;
    BR0 = BR0 & ~0x100u;
    BR0 = BR0 | 0x2u;
    FLASH(0x20000) = 0x60;
    FLASH(0x20000) = 0x03;
    FLASH(0) = 0x90;
    FLASH(0) = 0xFF;
    for (n = 0; n < 400; n++) { }
}

void hal_flash_erase_start(uint32_t addr)
{
    FLASH(0) = 0x50;           /* clear status */
    FLASH(0) = 0x20;           /* block erase setup */
    FLASH(addr) = 0xD0;        /* confirm, at the block */
}

void hal_flash_program_start(uint32_t addr, uint32_t word)
{
    FLASH(0) = 0x50;
    FLASH(0) = 0x40;           /* program setup */
    FLASH(addr) = word;
}

uint32_t hal_flash_status(uint32_t addr) { return FLASH(addr); }

void hal_flash_read_mode(uint32_t addr)
{
    (void)addr;
    FLASH(0) = 0x50;
    FLASH(0) = 0xFF;           /* read array */
}
