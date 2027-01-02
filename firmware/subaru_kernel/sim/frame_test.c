/*
 * Host test of the HCAN2 mailbox bit-packing helpers (src/hcan2_frame.h).
 *
 * These helpers lay a CAN id and data-length into the mailbox control words in
 * the exact bit positions the SH7058's HCAN2 cell uses. The hardware can't be
 * driven here, but this checks the one error-prone part -- the bit arithmetic
 * -- against hand-worked values. Run by `make frame-test`.
 */
#include <stdio.h>
#include "hcan2_frame.h"

static int fails = 0;
#define CHECK(cond) do { \
    if (!(cond)) { printf("FAIL line %d: %s\n", __LINE__, #cond); fails++; } \
} while (0)

int main(void)
{
    /* Standard diagnostic ids: id sits in CTRLH bits 14..4 (id << 4). */
    CHECK(hcan2_ctrlh_std(0x7E0) == 0x7E00);
    CHECK(hcan2_ctrlh_std(0x7E8) == 0x7E80);
    CHECK(hcan2_ctrlh_std(0x000) == 0x0000);
    CHECK(hcan2_ctrlh_std(0x7FF) == 0x7FF0);
    /* id out of range is masked to 11 bits, not allowed to bleed up */
    CHECK(hcan2_ctrlh_std(0xFFFF) == 0x7FF0);

    /* Round-trip id recovery. */
    CHECK(hcan2_ctrlh_id(0x7E00) == 0x7E0);
    CHECK(hcan2_ctrlh_id(0x7E80) == 0x7E8);
    CHECK(hcan2_ctrlh_id(hcan2_ctrlh_std(0x123)) == 0x123);

    /* IDE (bit2) tells standard from extended. std frames have it clear. */
    CHECK(hcan2_ctrlh_is_std(hcan2_ctrlh_std(0x7E0)) == 1);
    CHECK(hcan2_ctrlh_is_std(0x0004) == 0);

    /* DLC lives in CTRLL bits 3..0; setting it must leave the config bits
     * (MBC etc.) that the boot loader put in the high bits alone. */
    CHECK(hcan2_ctrll_dlc(0x0A08) == 8);
    CHECK(hcan2_ctrll_set_dlc(0x0A00, 8) == 0x0A08);
    CHECK(hcan2_ctrll_set_dlc(0x0A0F, 8) == 0x0A08);   /* replaces old DLC */
    CHECK(hcan2_ctrll_dlc(hcan2_ctrll_set_dlc(0xFFF0, 8)) == 8);
    CHECK((hcan2_ctrll_set_dlc(0xFFF0, 8) & 0xFFF0) == 0xFFF0);

    if (fails == 0)
        printf("frame-test: all checks passed\n");
    return fails ? 1 : 0;
}
