/*
 * NoDiCE Subaru kernel -- real-chip hardware layer for the Denso SH7058.
 *
 * This backs the hal.h calls that kernel.c makes, on the actual ECU. The same
 * kernel.c is tested on a PC against sim/hal_sim.c; this file is the silicon
 * version. It is COMPILED (make check-target, sh-elf-gcc) to prove it builds
 * and links for the SH-2E target, but it has NOT been run on a chip. Every
 * register it touches is a documented fact (see sh7058_regs.h); the few places
 * that depend on how the Denso boot loader left the CAN cell are marked
 * "BENCH" -- confirm them on a spare ECU before trusting a read on a car.
 *
 * Read path (what the kernel needs first):
 *   - hal_read8   : the SH7058 maps its 1 MB flash at 0x00000000 and executes
 *                   from it, so a read is an ordinary load -- no flash
 *                   controller involved (confirmed from the ROM reset vector).
 *   - hal_can_rx/tx : the boot loader has already set up HCAN0 and used it to
 *                   upload this kernel, so we inherit its bit timing, mailbox
 *                   configuration and acceptance filters and only move frames
 *                   through the mailboxes. No CAN re-init (which could drop the
 *                   live diagnostic session) is done here.
 *
 * Write path (erase/program): full 0.18um download-mode sequence, ready for
 * when the kernel's K_FLASH_* commands are wired. It stays gated
 * (platf reflash_enabled) and the kernel does not expose those commands yet.
 */
#include "hal.h"
#include "protocol.h"
#include "sh7058_regs.h"
#include "hcan2_frame.h"

/* ============================ small CPU helpers ========================= */

static inline void nop(void)            { __asm__ volatile("nop"); }
static inline unsigned long get_vbr(void)
{ unsigned long v; __asm__ volatile("stc vbr,%0" : "=r"(v)); return v; }
static inline void set_vbr(unsigned long v)
{ __asm__ volatile("ldc %0,vbr" : : "r"(v)); }
static inline unsigned long get_sr(void)
{ unsigned long v; __asm__ volatile("stc sr,%0" : "=r"(v)); return v; }
static inline void set_sr(unsigned long v)
{ __asm__ volatile("ldc %0,sr" : : "r"(v)); }

/* Raise the interrupt mask to 0xF (all blocked); return the old SR. */
static unsigned long irq_disable(void)
{
    unsigned long sr = get_sr();
    set_sr(sr | 0x000000F0u);
    return sr;
}
static void irq_restore(unsigned long sr) { set_sr(sr); }

/* ================================ memory ================================ */

uint8_t hal_read8(uint32_t addr)
{
    return REG8(addr);
}

/* ================================ watchdog ============================== */
/* Key-protected 16-bit writes (H8S/SH WDT): TCNT write = 0x5A00 | count. We
 * just reset the count; the boot loader owns the WDT's mode/period. */

void hal_kick_watchdog(void)
{
    WDT_TCSR_TCNT_W = 0x5A00u;            /* TCNT = 0 */
}

void hal_reset(void)
{
    /* Arm a reset on WDT overflow (RSTCSR: 0x5A00 | RSTE=0x40), put the WDT in
     * watchdog mode at the fastest clock and let it overflow. */
    WDT_RSTCSR_W    = 0x5A40u;            /* RSTE = 1 */
    WDT_TCSR_TCNT_W = 0x5A00u;            /* TCNT = 0 */
    WDT_TCSR_TCNT_W = 0xA500u | 0x40u;    /* TCSR: TME=1, watchdog mode, CKS=0 */
    for (;;)
        ;                                  /* overflow resets the chip */
}

/* ================================== CAN ================================= */
/* We inherit the boot loader's HCAN0 setup and only shuttle frames through the
 * mailboxes. On the Denso SH7058 gasoline ECU with ISO 15765 (MY07+, which
 * covers the 2013 WRX) the boot loader's diagnostic mailboxes are:
 *   RX (tester 0x7E0) = mailbox 14,  TX (reply 0x7E8) = mailbox 15.
 * The pending-bit registers are split MB0..15 in the *0 word and MB16..31 in
 * the *1 word, with bit N = mailbox N (MB0 = LSB); a bit is cleared/armed by
 * writing a 1 to it.
 *
 * SOURCE (settled each, not guessed): both the mailbox assignment and the bit
 * order are confirmed by the public FastECU/rimwall Subaru kernel
 * (miikasyvanen/FastECU-kernels, cmd_parser.c can_rx8bytes/can_tx8bytes, the
 * `#if defined SH7058 ... #elif defined CAN_TP` branch -- its RXPR0.BIT.MB14 /
 * RXPR0.WORD=0x4000 and TXPR0.BIT.MB15 / TXACK0.WORD=0x8000 give MB14/MB15 and
 * bit N = MB N directly). HCAN0 base 0xFFFFD000 and the register layout are
 * cross-checked against the Ghidra teardown of the stock AE5L600L ROM (see
 * /mnt/project-files/knowledge/subaru-wrx-2013.md). GPLv3 source read for its
 * hardware facts only; no code copied.
 *
 * RX still auto-discovers the mailbox by scanning RXPR and matching the tester
 * id, so it lands on 14 on its own and is robust to a different filter config;
 * TX is pinned to 15 (the loader's TX-configured mailbox) and we set its id +
 * DLC before sending. A wrong constant would only mean no comms -- it cannot
 * corrupt anything. */

#define TX_MBOX   15u                     /* FastECU SH7058 CAN_TP: reply MB */
#define RX_MBOX   14u                     /* (informational; RX auto-scans)  */

static int rxpr_is_set(unsigned n)
{
    return n < 16 ? (HCAN0_RXPR0 & (1u << n))
                  : (HCAN0_RXPR1 & (1u << (n - 16)));
}
static void rxpr_clear(unsigned n)        /* write 1 to clear */
{
    if (n < 16) HCAN0_RXPR0 = (unsigned short)(1u << n);
    else        HCAN0_RXPR1 = (unsigned short)(1u << (n - 16));
}
static int txack_is_set(unsigned n)
{
    return n < 16 ? (HCAN0_TXACK0 & (1u << n))
                  : (HCAN0_TXACK1 & (1u << (n - 16)));
}
static void txack_clear(unsigned n)
{
    if (n < 16) HCAN0_TXACK0 = (unsigned short)(1u << n);
    else        HCAN0_TXACK1 = (unsigned short)(1u << (n - 16));
}
static void txpr_set(unsigned n)
{
    if (n < 16) HCAN0_TXPR0 = (unsigned short)(1u << n);
    else        HCAN0_TXPR1 = (unsigned short)(1u << (n - 16));
}

int hal_can_rx(uint8_t out[8])
{
    for (unsigned n = 0; n < 32; n++) {
        if (!rxpr_is_set(n))
            continue;
        /* Only hand the kernel frames from the tester (0x7E0); anything else
         * that slipped through the filter is cleared and skipped. */
        if (hcan2_ctrlh_is_std(HCAN0_MB_CTRLH(n)) &&
            hcan2_ctrlh_id(HCAN0_MB_CTRLH(n)) == KERNEL_REQ_ID) {
            volatile uint8_t *d = (volatile uint8_t *)HCAN0_MB_DATA(n);
            for (int i = 0; i < 8; i++)
                out[i] = d[i];
            rxpr_clear(n);
            return 1;
        }
        rxpr_clear(n);
    }
    return 0;
}

void hal_can_tx(const uint8_t data[8])
{
    unsigned n = TX_MBOX;

    /* Let any previous transmit from this mailbox finish. */
    for (unsigned g = 0; txack_is_set(n) == 0 && g < 2; g++)
        ;                                  /* fall through quickly on first use */
    txack_clear(n);

    HCAN0_MB_CTRLH(n) = hcan2_ctrlh_std(KERNEL_RESP_ID);
    HCAN0_MB_CTRLL(n) = hcan2_ctrll_set_dlc(HCAN0_MB_CTRLL(n), 8);
    volatile uint8_t *d = (volatile uint8_t *)HCAN0_MB_DATA(n);
    for (int i = 0; i < 8; i++)
        d[i] = data[i];

    txpr_set(n);

    /* Wait until it has left, kicking the watchdog; bounded so a stuck bus
     * can't hang the kernel forever. */
    for (unsigned long g = 0; g < 2000000u; g++) {
        if (txack_is_set(n)) {
            txack_clear(n);
            return;
        }
        if ((g & 0x3FF) == 0)
            hal_kick_watchdog();
    }
}

/* ============================== flash (write) ==========================
 * SH7058 0.18um download-mode programming. Facts from the Renesas SH7058
 * hardware manual's flash chapter (FKEY/FCCS/FPCS/FECS/FTDAR sequence, the
 * FPEFEQ frequency parameter, the erase-block map and 128-byte write unit).
 * Written from scratch for NoDiCE. The kernel does not call these yet; they
 * are here for the write step and stay behind platf_reflash_enabled. BENCH
 * before any real erase/write.
 */

/* Download destinations: on the 7058, erase microcode at 0xFFFF1000, write at
 * 0xFFFF2000 (the 2 x 4 KB area the kernel leaves free below itself at
 * 0xFFFF3000). FTDAR selects them (TDA field). */
#define FL_ERASE_BASE   0xFFFF1000u
#define FL_WRITE_BASE   0xFFFF2000u
#define FTDAR_ERASE     0x02u
#define FTDAR_WRITE     0x04u
#define FL_FPEFEQ       (40u * 100u)       /* Pphi = 40 MHz */
#define FL_MAXROM       (FLASH_SIZE - 1u)

/* Entry points inside each downloaded microcode (Renesas layout):
 *   +32 init(FPEFEQ, FUBRA)   +16 erase(block) / write(src, dst) */
typedef uint32_t (*fl_init_fn)(uint32_t fpefeq, uint32_t fubra);
typedef uint32_t (*fl_erase_fn)(uint32_t block);
typedef uint32_t (*fl_write_fn)(uint32_t src, uint32_t dst);

/* Erase-block start addresses on the 7058: 8 x 4 KB then 7 x 128 KB. */
static const uint32_t fblocks[] = {
    0x00000000u, 0x00001000u, 0x00002000u, 0x00003000u,
    0x00004000u, 0x00005000u, 0x00006000u, 0x00007000u,
    0x00008000u, 0x00020000u, 0x00040000u, 0x00060000u,
    0x00080000u, 0x000A0000u, 0x000C0000u, 0x000E0000u,
    0x00100000u,                                /* end delimiter */
};
#define FL_NBLOCKS  (int)(sizeof fblocks / sizeof fblocks[0] - 1)

static int reflash_enabled = 0;

static int download_microcode(uint32_t base, uint8_t ftdar, int is_erase)
{
    volatile uint8_t *dpfr = (volatile uint8_t *)(unsigned long)base;
    *dpfr = 0xFF;                               /* preload "error" */

    if (is_erase) { FLASH_FPCS = 0; FLASH_FECS = 1; }
    else          { FLASH_FECS = 0; FLASH_FPCS = 1; }
    FLASH_FTDAR = ftdar;

    FLASH_FKEY = 0xA5u;
    FLASH_FCCS = (uint8_t)(FLASH_FCCS | FLASH_FCCS_SCO);   /* start copy */
    nop(); nop(); nop(); nop(); nop(); nop(); nop(); nop();

    uint8_t r = *dpfr;
    if (r == 0xFF)                              /* unchanged -> download failed */
        return 0;
    if (r != 0)                                 /* non-zero -> error flags set */
        return 0;
    return 1;
}

int hal_flash_init(void)
{
    reflash_enabled = 0;

    FLASH_FKEY = 0x33u;                          /* 180nm FKEY is RW */
    if (FLASH_FKEY != 0x33u)
        return 0;
    if (FLASH_FCCS != FLASH_FCCS_FWE)            /* expect 0x80 (FWE, no FLER) */
        return 0;
    if (FLASH_RAMER)                             /* RAMER must be disabled */
        return 0;

    /* Copying the microcode overlays the vector area, so block interrupts and
     * point VBR at 0 while it runs. */
    unsigned long sr = irq_disable();
    unsigned long vbr = get_vbr();
    set_vbr(0);

    int ok = download_microcode(FL_ERASE_BASE, FTDAR_ERASE, 1) &&
             download_microcode(FL_WRITE_BASE, FTDAR_WRITE, 0);

    set_vbr(vbr);
    irq_restore(sr);
    FLASH_FKEY = 0;
    if (!ok)
        return 0;

    fl_init_fn erase_init = (fl_init_fn)(unsigned long)(FL_ERASE_BASE + 32);
    fl_init_fn write_init = (fl_init_fn)(unsigned long)(FL_WRITE_BASE + 32);
    if (erase_init(FL_FPEFEQ, 0))
        return 0;
    if (write_init(FL_FPEFEQ, 0))
        return 0;
    return 1;
}

void hal_flash_unprotect(void) { reflash_enabled = 1; }
void hal_flash_protect(void)   { reflash_enabled = 0; }

uint32_t hal_flash_erase(uint32_t addr)
{
    int block = -1;
    for (int i = 0; i < FL_NBLOCKS; i++)
        if (fblocks[i] == addr) { block = i; break; }
    if (block < 0)
        return 1;                                /* not a block boundary */
    if (!reflash_enabled)
        return 0;

    fl_erase_fn erase = (fl_erase_fn)(unsigned long)(FL_ERASE_BASE + 16);
    FLASH_FKEY = 0x5Au;
    uint32_t fpfr = erase((uint32_t)block);
    FLASH_FKEY = 0;
    return fpfr;                                 /* 0 = ok */
}

uint32_t hal_flash_write(uint32_t dest, const uint8_t *src, uint32_t len)
{
    if (dest > FL_MAXROM)        return 1;
    if (dest & 0x7Fu)            return 1;       /* 128-byte aligned */
    if (len  & 0x7Fu)            return 1;       /* multiple of 128  */
    if (!reflash_enabled)        return 0;

    fl_write_fn write = (fl_write_fn)(unsigned long)(FL_WRITE_BASE + 16);
    while (len) {
        FLASH_FKEY = 0x5Au;
        uint32_t fpfr = write((uint32_t)(unsigned long)src, dest);
        FLASH_FKEY = 0;
        if (fpfr)
            return fpfr;
        const volatile uint8_t *a = (const volatile uint8_t *)(unsigned long)dest;
        for (int i = 0; i < 128; i++)            /* verify */
            if (a[i] != src[i])
                return 1;
        dest += 128;
        src  += 128;
        len  -= 128;
    }
    return 0;
}
