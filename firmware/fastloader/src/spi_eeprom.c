/*
 * NoDiCE fast loader -- the ECU's EEPROM (a 95080-style serial chip on the
 * CPU's QSPI bus). READ ONLY: the chip's write commands are not in here.
 *
 * The register values are the ones the ECU's own boot code uses to read this
 * chip (0x1739C sets the bus up, 0x17440 runs a transfer, 0x17698 reads the
 * EEPROM), checked against the engine software's own EEPROM code (0x35F28).
 *
 * Plain C on top of hal.h, so the pretend ECU runs the same register writes
 * against a simulated bus and chip.
 */
#include "hal.h"
#include "protocol.h"

#define QSMCMMCR   0x705000u
#define QSPI_IL    0x705007u        /* interrupt level (8 bit) */
#define PORTQS     0x705014u
#define PQSPAR     0x705016u        /* (8 bit) */
#define DDRQS      0x705017u        /* (8 bit) */
#define SPCR0      0x705018u
#define SPCR1      0x70501Au
#define SPCR2      0x70501Cu
#define SPCR3      0x70501Eu        /* (8 bit) */
#define SPSR       0x70501Fu        /* (8 bit) */
#define RX_RAM     0x705140u
#define TX_RAM     0x705180u
#define CMD_RAM    0x7051C0u

#define SPE        0x8000u
#define SPIF       0x80u
#define CONT       0x80u            /* keep the chip selected after this byte */
#define DT         0x20u            /* pause after this byte (deselect time)  */

#define EE_READ    0x03u
#define EE_RDSR    0x05u
#define QUEUE      32u
#define HEADER     3u               /* command + 16-bit address */

/* Which chip-select code reaches the EEPROM. The boot code (0x17978) has one
   table for CPU ID 0x3500, where it is 2, and others for the rest, all 0. */
uint8_t eeprom_select(void)
{
    return (hal_immr() >> 16) == 0x3500u ? 2 : 0;
}

static int wait_until(uint32_t addr16, uint16_t mask, uint16_t want)
{
    uint32_t t0 = hal_ticks(), limit = 20u * hal_ticks_per_ms();
    while ((hal_io_read16(addr16) & mask) != want) {
        hal_kick_watchdog();
        if (hal_ticks() - t0 > limit) return 0;
    }
    return 1;
}

static void clear_done(void)
{
    /* the flag only clears when it is read as set first */
    hal_io_write8(SPSR, (uint8_t)(hal_io_read8(SPSR) & ~SPIF));
}

static void bus_setup(void)
{
    (void)wait_until(SPCR1, SPE, 0);                 /* let a running transfer end */
    hal_io_write16(SPCR1, (uint16_t)(hal_io_read16(SPCR1) & ~SPE));
    hal_io_write16(QSMCMMCR, 0x0080);
    hal_io_write8(QSPI_IL, 0);
    hal_io_write16(PORTQS, (uint16_t)((hal_io_read16(PORTQS) & 0xFF00u) | 0x78u));  /* selects idle high */
    hal_io_write8(PQSPAR, 0x7B);
    hal_io_write8(DDRQS, 0x7E);
    hal_io_write16(SPCR0, 0xA01C);                   /* master, 8 bits, mode 0, about 1 MHz */
    hal_io_write16(SPCR1, 0x0019);
    hal_io_write16(SPCR2, 0);
    hal_io_write8(SPCR3, 0);
    clear_done();
}

/* Run bytes 0..n-1 of the queue as one chip-selected transfer. */
static int transfer(uint32_t n)
{
    uint8_t cs = eeprom_select();
    uint32_t i;
    for (i = 0; i < n; i++)
        hal_io_write8(CMD_RAM + i, (uint8_t)((i + 1 < n ? CONT : DT) | cs));
    clear_done();
    hal_io_write16(SPCR2, (uint16_t)((n - 1) << 8));
    hal_io_write16(SPCR1, (uint16_t)(hal_io_read16(SPCR1) | SPE));
    i = (uint32_t)wait_until(SPCR3, SPIF, SPIF);     /* SPSR is SPCR3's low byte */
    clear_done();
    return (int)i;
}

/* The chip's status register. Returns 0 when the bus never finished. */
int eeprom_status(uint8_t *status)
{
    bus_setup();
    hal_io_write16(TX_RAM, EE_RDSR);
    hal_io_write16(TX_RAM + 2, 0);
    if (!transfer(2)) return 0;
    *status = (uint8_t)hal_io_read16(RX_RAM + 2);
    return 1;
}

/* Read n bytes at chip address off. Returns 0 when the bus never finished. */
int eeprom_read(uint32_t off, uint8_t *out, uint32_t n)
{
    bus_setup();
    while (n) {
        uint32_t k = n > QUEUE - HEADER ? QUEUE - HEADER : n, i;
        hal_io_write16(TX_RAM, EE_READ);
        hal_io_write16(TX_RAM + 2, (uint16_t)((off >> 8) & 0xFFu));
        hal_io_write16(TX_RAM + 4, (uint16_t)(off & 0xFFu));
        for (i = 0; i < k; i++) hal_io_write16(TX_RAM + 2 * (HEADER + i), 0);
        hal_kick_watchdog();
        if (!transfer(HEADER + k)) return 0;
        for (i = 0; i < k; i++) *out++ = (uint8_t)hal_io_read16(RX_RAM + 2 * (HEADER + i));
        off += k;
        n -= k;
    }
    return 1;
}
