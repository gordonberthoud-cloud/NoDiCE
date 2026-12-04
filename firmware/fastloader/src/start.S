/* NoDiCE fast loader -- entry point. The PBL jumps here (0x7F81D0).
   We keep the PBL's stack, clear our zero-initialised variables and run. */
        .section .text.start, "ax"
        .globl  _start
_start:
        lis     3, __bss_start@ha
        addi    3, 3, __bss_start@l
        lis     4, __bss_end@ha
        addi    4, 4, __bss_end@l
        li      0, 0
1:      cmplw   3, 4
        bge     2f
        stb     0, 0(3)
        addi    3, 3, 1
        b       1b
2:      b       loader_main

/* Reset the ECU the way Volvo's loader does: machine checks off, then a
   store to flash address 0 (a bus error -> checkstop -> reset). */
        .text
        .globl  hal_reset_asm
hal_reset_asm:
        li      3, 0x2942
        mtmsr   3
        li      31, 0
        li      10, 0
        sth     10, 0(31)
3:      b       3b

        .section .note.GNU-stack,"",@progbits
