/*
 * NoDiCE Subaru kernel -- CAN / ISO-TP protocol constants.
 *
 * Keep in step with nodice/protocols/subaru.py (the PC side, KernelClient).
 *
 * The kernel runs in the ECU's RAM at 0xFFFF3000 in place of a flash tool's
 * own kernel, and talks ISO 15765 (ISO-TP) on the standard Subaru diagnostic
 * CAN ids: it listens on 0x7E0 and answers on 0x7E8, 11-bit, 500 kbit/s.
 *
 * Every message carries the command word 0xBEEF then a sub-command byte:
 *
 *   request:  [0xBE, 0xEF, sub, body...]
 *   reply:    [0xBE, 0xEF, sub | 0x40, data...]      (sub | 0x40 = "done")
 *   refusal:  [0xBE, 0xEF, sub]                       (the bare sub, no 0x40)
 *
 * Messages longer than 7 bytes use ISO-TP first/consecutive frames with flow
 * control, exactly like the PC side's IsoTpLink.
 *
 * This file and kernel.c are a clean-room implementation for NoDiCE. The wire
 * protocol (the 0xBEEF commands, the checksum constant) is a fact taken from
 * the open-source npkern/FastECU protocol; no code was copied.
 */
#ifndef NODICE_SUBARU_PROTOCOL_H
#define NODICE_SUBARU_PROTOCOL_H

#include <stdint.h>

#define SK_VERSION      1

/* Diagnostic CAN ids (11-bit): the tester sends on 0x7E0, the ECU answers on
 * 0x7E8. kernel.c is id-agnostic (it only sees frame payloads); the real-chip
 * CAN layer (hal_sh7058.c) uses these to address its TX mailbox and filter RX.
 * Keep in step with nodice/protocols/subaru.py (REQ_ID / RESP_ID). */
#define KERNEL_REQ_ID   0x7E0
#define KERNEL_RESP_ID  0x7E8

#define KERNEL_COMM_HI  0xBE
#define KERNEL_COMM_LO  0xEF

/* sub-commands (request byte 2) */
#define K_ID            0x01    /* -> [BE EF 41] + id text                     */
#define K_CRC           0x02    /* a3..a0 n2 n1 n0 -> [BE EF 42] c3 c2 c1 c0   */
#define K_READ_AREA     0x03    /* a3..a0 l1 l0 -> [BE EF 43] + l bytes         */
#define K_PROG_VOLT     0x04
#define K_MAX_MSG       0x05
#define K_MAX_BLK       0x06
/* write path:
 *   K_FLASH_ENABLE  (no body)           -> [BE EF 60] s        s=0 ready to write
 *   K_FLASH_DISABLE (no body)           -> [BE EF 61]
 *   K_WRITE_BUFFER  a3..a0 + N*128 data -> [BE EF 62] r3 r2 r1 r0   r=0 ok
 *   K_ERASE         a3..a0 (block start)-> [BE EF 63] r3 r2 r1 r0   r=0 ok
 * A refusal is the bare sub (no 0x40). */
#define K_FLASH_ENABLE  0x20
#define K_FLASH_DISABLE 0x21
#define K_WRITE_BUFFER  0x22
#define K_ERASE         0x23
#define K_COMMIT        0x24
#define K_BLANK         0x25

/* External serial EEPROM (Microwire 93Cxx), for cloning (immobilizer + VIN).
 *   K_EEPROM_INFO  (no body)            -> [BE EF 70] present sz_hi sz_lo
 *       present = 1 if a chip answered on the traced wiring, else refusal.
 *       sz = chip size in bytes (256 = 93C56, 512 = 93C66). READ-ONLY probe.
 *   K_EEPROM_READ  a1 a0 n1 n0          -> [BE EF 71] + n bytes (byte address)
 *   K_EEPROM_WRITE a1 a0 + data         -> [BE EF 72] r     r=0 ok (read-back
 *                                          verified; write refused if r!=0)
 * A refusal (bare sub) means no chip / untraced wiring / out-of-range / verify
 * failed. The HAL only ever drives the ONE chip-select pin it has traced for
 * this ECU (never probes other pins on a live car), and size detection uses
 * reads only. */
#define K_EEPROM_INFO   0x30
#define K_EEPROM_READ   0x31
#define K_EEPROM_WRITE  0x32

#define K_DONE(sub)     ((sub) | 0x40)

/* The 32-bit checksum constant the kernel uploader uses for its payload
   (0x5AA5A55A - sum of big-endian 32-bit words). Shared with the image and
   calibration checksums (checksums_subaru.py). */
#define KERNEL_CHECKSUM_CONST  0x5AA5A55Au

/* SH7058: 1 MB internal flash, on-chip RAM 0xFFFF0000.. ; the kernel lives at
   0xFFFF3000 (where the stock boot loader's RequestDownload puts it). */
#define FLASH_SIZE      0x100000u
#define RAM_BASE        0xFFFF0000u
#define RAM_END         0xFFFFC000u
#define KERNEL_ADDR     0xFFFF3000u

#endif
