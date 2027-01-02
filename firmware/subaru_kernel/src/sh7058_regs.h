/*
 * SH7058 on-chip register facts used by the Subaru kernel's real-chip HAL.
 *
 * These are hardware facts (module base addresses and register bit layouts)
 * taken from the Renesas SH7058 hardware manual's register list, cross-checked
 * against the public SH7058 register map (fenugrec/nissutils) and the SH7058
 * iodefine header. Register *addresses and bit positions* are facts, not code;
 * this file is written from scratch for NoDiCE (plain accessors, not the vendor
 * struct/bitfield style) and copies no source.
 *
 * NONE of this has been verified on real silicon yet -- see hal_sh7058.c.
 *
 * SH7058 on-chip I/O module bases (offset area 0xFFFF0000):
 *   HCAN0 D000, HCAN1 D800, FLASH E800, WDT EC10, BSC(RAMER) EC20, SCI F000,
 *   ATU-II F400, A/D F800.
 */
#ifndef NODICE_SH7058_REGS_H
#define NODICE_SH7058_REGS_H

#define REG8(a)   (*(volatile unsigned char  *)(unsigned long)(a))
#define REG16(a)  (*(volatile unsigned short *)(unsigned long)(a))

/* ======================= HCAN2 (CAN controller) =========================
 * SH7058 has two HCAN2 cells: HCAN0 @ 0xFFFFD000, HCAN1 @ 0xFFFFD800. The
 * Subaru diagnostic bus (SSM / reflash, 500 kbit/s) is HCAN0.
 *
 * Control block (16-bit registers):
 *   +0x00 MCR    master control  (RSTRQ = bit0, HLTRQ = bit1, ... reset/halt)
 *   +0x02 GSR    general status  (RSB = bit2 -> 0 when out of reset/halt)
 *   +0x04 BCR1   bit config 1    (TSEG1/TSEG2/SJW -- bit timing)
 *   +0x06 BCR0   bit config 0    (BRP -- baud prescaler, low byte)
 *   +0x08 IRR    interrupt requests
 *   +0x0A IMR    interrupt masks
 *   +0x0C TEC/REC error counters
 * Mailbox bitmap registers: 32 mailboxes split as MBxx1 = MB31..16,
 * MBxx0 = MB15..0. Write 1 to a bit to act on / clear that mailbox.
 *   +0x20/0x22 TXPR1/0   set bit -> request transmit of mailbox n
 *   +0x30/0x32 TXACK1/0  bit set when mailbox n finished transmitting
 *   +0x40/0x42 RXPR1/0   bit set when mailbox n received a data frame
 * Mailboxes: MB[32], 32 bytes each, MB0 @ 0xFFFFD100, MBn @ MB0 + n*0x20:
 *   +0x00 CTRLH : [15]=res [14:4]=standard id [3]=RTR [2]=IDE [1:0]=ext id hi
 *   +0x02 CTRLM : extended id low (unused for 11-bit)
 *   +0x04 CTRLL : [10:8]=MBC config ... [3:0]=DLC (data length)
 *   +0x06 TMSTP : timestamp
 *   +0x08 DATA[8] : the 8 message data bytes
 *   +0x10 LAFMH / +0x12 LAFML : acceptance filter mask
 */
#define HCAN0_BASE      0xFFFFD000u

#define HCAN0_MCR       REG16(HCAN0_BASE + 0x00)
#define HCAN0_GSR       REG16(HCAN0_BASE + 0x02)
#define HCAN0_BCR1      REG16(HCAN0_BASE + 0x04)
#define HCAN0_BCR0      REG16(HCAN0_BASE + 0x06)
#define HCAN0_IRR       REG16(HCAN0_BASE + 0x08)
#define HCAN0_IMR       REG16(HCAN0_BASE + 0x0A)

#define HCAN0_MCR_RSTRQ   0x0001u
#define HCAN0_MCR_HLTRQ   0x0002u
#define HCAN0_GSR_RSB     0x0004u

#define HCAN0_TXPR1     REG16(HCAN0_BASE + 0x20)
#define HCAN0_TXPR0     REG16(HCAN0_BASE + 0x22)
#define HCAN0_TXACK1    REG16(HCAN0_BASE + 0x30)
#define HCAN0_TXACK0    REG16(HCAN0_BASE + 0x32)
#define HCAN0_RXPR1     REG16(HCAN0_BASE + 0x40)
#define HCAN0_RXPR0     REG16(HCAN0_BASE + 0x42)

#define HCAN0_MB(n)         (HCAN0_BASE + 0x100u + (unsigned)(n) * 0x20u)
#define HCAN0_MB_CTRLH(n)   REG16(HCAN0_MB(n) + 0x00)
#define HCAN0_MB_CTRLM(n)   REG16(HCAN0_MB(n) + 0x02)
#define HCAN0_MB_CTRLL(n)   REG16(HCAN0_MB(n) + 0x04)
#define HCAN0_MB_DATA(n)    (HCAN0_MB(n) + 0x08)      /* volatile u8[8] */

/* ============================ WDT (watchdog) ============================
 * WDT @ 0xFFFFEC10. Byte reads: TCSR @ +0, TCNT @ +1, RSTCSR @ +3. Writes are
 * 16-bit and key-protected (standard H8S/SH WDT): TCNT write = 0x5A00|count,
 * TCSR write = 0xA500|value, both to +0; RSTCSR write = 0xA500 (clear) /
 * 0x5A00|value to +2.
 */
#define WDT_TCSR_TCNT_W  REG16(0xFFFFEC10)   /* 16-bit write: TCSR(hi)/TCNT */
#define WDT_RSTCSR_W     REG16(0xFFFFEC12)   /* 16-bit write: RSTCSR        */
#define WDT_TCNT_R       REG8(0xFFFFEC11)

/* =========================== FLASH (0xFFFFE800) =========================
 * 0.18um flash, download-mode programming. FCCS bit FWE = 0x80 (good state),
 * FLER = 0x10, SCO = 0x01. FPCS/FECS bit0 select write/erase microcode. FKEY
 * is an 8-bit RW register (0x33 probe, 0xA5 to download, 0x5A to run). FTDAR
 * picks the download destination (TDER = bit7 error). RAMER must be 0.
 */
#define FLASH_FCCS      REG8(0xFFFFE800)
#define FLASH_FPCS      REG8(0xFFFFE801)
#define FLASH_FECS      REG8(0xFFFFE802)
#define FLASH_FKEY      REG8(0xFFFFE804)
#define FLASH_FMATS     REG8(0xFFFFE805)
#define FLASH_FTDAR     REG8(0xFFFFE806)
#define FLASH_RAMER     REG16(0xFFFFEC26)

#define FLASH_FCCS_FWE   0x80u
#define FLASH_FCCS_FLER  0x10u
#define FLASH_FCCS_SCO   0x01u
#define FLASH_FTDAR_TDER 0x80u

/* ---- SCI3 (serial), used as the Microwire clock/data for the ext EEPROM ----
 * Basic SH7058 SCI register file, 8-bit registers, base 0xFFFFF018. Offsets are
 * the standard SCI order SMR/BRR/SCR/TDR/SSR/RDR/SCMR. Confirmed that THIS ECU's
 * EEPROM driver uses SCI3 (0xFFFFF018) from the Ghidra teardown of AE5L600L. */
#define SCI3_SMR    REG8(0xFFFFF018)     /* C/A=0x80 selects clocked-sync mode */
#define SCI3_BRR    REG8(0xFFFFF019)
#define SCI3_SCR    REG8(0xFFFFF01A)     /* TE 0x20, RE 0x10, CKE0 0x01         */
#define SCI3_TDR    REG8(0xFFFFF01B)
#define SCI3_SSR    REG8(0xFFFFF01C)     /* TDRE 0x80, RDRF 0x40, TEND 0x04     */
#define SCI3_RDR    REG8(0xFFFFF01D)
#define SCI3_SCMR   REG8(0xFFFFF01E)     /* SDIR 0x08 = MSB-first               */

#define SCI_SSR_TDRE  0x80u
#define SCI_SSR_RDRF  0x40u
#define SCI_SSR_ORER  0x20u
#define SCI_SSR_TEND  0x04u
#define SCI_SCR_TE    0x20u
#define SCI_SCR_RE    0x10u
#define SCI_SCR_CKE0  0x01u
#define SCI_SMR_CA    0x80u
#define SCI_SCMR_SDIR 0x08u

/* ---- Port J: bit 2 (PJ2) is the EEPROM chip-select, active-high ----
 * Confirmed from AE5L600L: the driver drives PJ2 via the set-pin helper with
 * mask 0x04, active-high; PJ3 is not touched. We only read/modify the PJ data
 * register and leave PJ's direction/function as the running ECU set it. */
#define PJ_DR       REG16(0xFFFFF76C)
#define PJ_EEP_CS   0x0004u              /* PJ2 */

#endif /* NODICE_SH7058_REGS_H */
