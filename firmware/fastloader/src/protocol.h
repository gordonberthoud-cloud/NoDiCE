/*
 * NoDiCE fast loader -- CAN protocol constants.
 *
 * Keep in step with nodice/fastloader.py (the PC side).
 *
 * Every frame is 8 bytes on the same CAN IDs the PBL set up (the IDs NoDiCE
 * already uses for the bootloader). Two kinds of frame:
 *
 *   command / status:  [0x7A, code, ...]          (byte 0 is always 0x7A)
 *   data:              [seq, d0 .. d6]            (seq is 0x00..0x6F, never 0x7A)
 *
 * so a data frame can never be mistaken for a command, and the other way round.
 * Data moves in blocks of up to 4 KB, each followed by a CRC-32 of the block.
 */
#ifndef NODICE_PROTOCOL_H
#define NODICE_PROTOCOL_H

#include <stdint.h>

#define FL_VERSION      2       /* 2: C_EEPROM and reading EE_BASE */

#define FL_ID           0x7A    /* byte 0 of every command / status frame */
#define FL_SEQ_MOD      0x70    /* data frames carry seq = index % 0x70     */
#define FL_DATA_PER     7       /* data bytes per data frame               */
#define FL_BLOCK        4096    /* bytes per block                         */
#define FL_UNIT         256     /* READ/WRITE/CRC lengths count 256-byte units */

/* PC -> ECU commands (byte 1)                    ECU answer (byte 1) */
#define C_HELLO         0x31    /* -> R_HELLO [7A 71 ver ftype nrx t2 t1 t0]     */
#define C_PEEK          0x32    /* a3..a0 -> R_PEEK [7A 72 w3 w2 w1 w0 0 0]      */
#define C_IDENT         0x33    /* -> R_IDENT [7A 73 0 mfr d1 d0 ftype 0]        */
#define C_READ          0x34    /* a3..a0 n1 n0 (n = 256-byte units)
                                   -> per block: data frames, then
                                      R_RBLOCK [7A 74 b1 b0 c3 c2 c1 c0]        */
#define C_READ_ACK      0x35    /* b1 b0 ok  (ok=1 next block, 0 = send again)  */
#define C_ABORT         0x36    /* leave read / write mode -> R_ABORT [7A 76]   */
#define C_EEPROM        0x37    /* -> R_EEPROM [7A 77 i3 i2 i1 i0 cs sr]: CPU ID
                                   (IMMR), chip select used, chip status      */
#define C_WRITE         0x38    /* a3..a0 n1 n0 -> R_WRITE [7A 78 0] then blocks */
#define C_WBLOCK_END    0x39    /* c3..c0 (CRC of block) -> R_WBLOCK [7A 79 b1 b0 st] */
#define C_WBLOCK_RETRY  0x3A    /* forget the current block -> R_WBLOCK st=E_CRC */
#define C_UNLOCK_BOOT   0x3B    /* 'B' 'O' 'O' 'T' -> R_UNLOCK [7A 7B 0]         */
#define C_CRC           0x3C    /* a3..a0 n1 n0 -> R_CRC [7A 7C c3 c2 c1 c0 0 0] */
#define C_ERASE         0x3E    /* a3..a0 -> R_ERASE [7A 7E st 0..]: st 1 = busy
                                   (repeated), 0 = done, 3 = was blank already  */
#define C_RESET         0x3F    /* 'R' 'S' 'T' -> resets, no answer.
                                   [FF C8 ..] (NoDiCE's wake-up) also resets.    */

#define R(c)            ((c) + 0x40)
#define R_ERROR         0x7F    /* [7A 7F cmd err x3 x2 x1 x0] x = address/status */

/* Error codes */
#define E_OK            0x00
#define E_RANGE         0x02    /* address / length outside what is allowed  */
#define E_LOCKED        0x03    /* boot area or 0x90000 block without unlock  */
#define E_CHIP          0x04    /* flash chip not the one we know how to write */
#define E_ERASE         0x05    /* chip reported an erase failure (x = status) */
#define E_PROGRAM       0x06    /* chip reported a program failure (x = addr)  */
#define E_VERIFY        0x07    /* read-back differs after programming (x = addr) */
#define E_NEEDS_ERASE   0x08    /* would need 0 -> 1 bits (x = addr)          */
#define E_CRC           0x09    /* block arrived damaged / incomplete: resend  */
#define E_TIMEOUT       0x0A    /* chip never finished (x = address)          */
#define E_STATE         0x0B    /* command not valid right now                */
#define E_UNKNOWN       0x0C    /* unknown command                            */
#define E_ALIGN         0x0D    /* address not aligned to a flash block / unit */

#define E_SPI           0x0E    /* the EEPROM's serial bus never finished     */

/* C_READ from here reads the EEPROM chip (which has no address of its own in
   the CPU's memory map). Read only: nothing else accepts these addresses. */
#define EE_BASE         0xEE000000u
#define EE_SIZE         0x400u

int     eeprom_status(uint8_t *status);
int     eeprom_read(uint32_t off, uint8_t *out, uint32_t n);
uint8_t eeprom_select(void);

/* Flash layout (ST M58BW016, bottom boot): 8 x 8 KB then 31 x 64 KB. */
#define FLASH_END       0x200000u
#define FLASH_SMALL_END 0x010000u
#define FLASH_SMALL     0x2000u
#define FLASH_BIG       0x10000u
#define FLASH_TYPE_ST32 4
#define FLASH_MFR_ST    0x20u
#define FLASH_DEV_BW016 0x8835u

/* Areas that can stop the ECU from starting if a write goes wrong:
   the boot block (the PBL) and the 0x90000 block (flash driver the boot
   code calls). Erasing/writing them needs C_UNLOCK_BOOT first. */
#define BOOT_END        0x020000u
#define DRIVER_START    0x090000u
#define DRIVER_END      0x0A0000u

/* PBL table in RAM: +4 -> address of the "software valid" marker that is
   cleared before the main area is erased, +8 -> the one for 0x1E0000. */
#define PBL_TABLE       0x7F8080u

#endif
