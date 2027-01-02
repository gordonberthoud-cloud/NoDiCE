/*
 * HCAN2 mailbox bit-packing helpers (pure, no hardware) for the SH7058.
 *
 * The one fiddly part of the CAN driver is laying an 11-bit CAN id and the
 * data-length code into the mailbox control words in the exact bit positions
 * the HCAN2 cell expects. Those positions are facts from the SH7058 register
 * map (see sh7058_regs.h): CTRLH bits[14:4] = standard id, and CTRLL bits[3:0]
 * = DLC. Keeping the arithmetic here, free of any register access, lets the
 * host test (tests/subaru_kernel_sim via the Makefile) check it without a chip.
 */
#ifndef NODICE_HCAN2_FRAME_H
#define NODICE_HCAN2_FRAME_H

#include <stdint.h>

/* CTRLH word for a standard (11-bit) data frame: id in bits 14..4, RTR=0,
 * IDE=0, extended-id bits 0. */
static inline uint16_t hcan2_ctrlh_std(uint16_t id)
{
    return (uint16_t)((id & 0x7FFu) << 4);
}

/* The standard id carried in a CTRLH word. */
static inline uint16_t hcan2_ctrlh_id(uint16_t ctrlh)
{
    return (uint16_t)((ctrlh >> 4) & 0x7FFu);
}

/* True if the frame is a standard (11-bit) data frame: IDE (bit2) clear. */
static inline int hcan2_ctrlh_is_std(uint16_t ctrlh)
{
    return (ctrlh & 0x0004u) == 0;
}

/* Data-length code held in a CTRLL word (bits 3..0). */
static inline uint8_t hcan2_ctrll_dlc(uint16_t ctrll)
{
    return (uint8_t)(ctrll & 0x000Fu);
}

/* CTRLL with the DLC field replaced by `dlc`, other bits (MBC config etc.)
 * left as they were -- so we keep whatever the boot loader configured. */
static inline uint16_t hcan2_ctrll_set_dlc(uint16_t ctrll, uint8_t dlc)
{
    return (uint16_t)((ctrll & ~0x000Fu) | (dlc & 0x000Fu));
}

#endif /* NODICE_HCAN2_FRAME_H */
