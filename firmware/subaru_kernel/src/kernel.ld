/* NoDiCE Subaru kernel link map: runs from on-chip RAM at 0xFFFF3000.
 * Flat image (objcopy -O binary) holds .text + .rodata + .data; .bss is
 * NOLOAD RAM after it, zeroed by start.S. Keep the whole thing well under the
 * stack at 0xFFFFBF00. */
OUTPUT_ARCH(sh)
ENTRY(_start)

MEMORY
{
    RAM (rwx) : ORIGIN = 0xFFFF3000, LENGTH = 0x00008000   /* to 0xFFFFB000 */
}

SECTIONS
{
    . = 0xFFFF3000;

    .text : {
        *(.text.start)          /* entry first, at 0xFFFF3000 */
        *(.text*)
        *(.rodata*)
    } > RAM

    .data : {
        . = ALIGN(4);
        *(.data*)
    } > RAM

    . = ALIGN(4);
    __bss_start = .;
    .bss (NOLOAD) : {
        *(.bss*)
        *(COMMON)
    } > RAM
    . = ALIGN(4);
    __bss_end = .;

    /DISCARD/ : { *(.comment) *(.note*) *(.eh_frame*) }
}
