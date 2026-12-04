/* NoDiCE fast loader: runs from internal RAM, loaded and started at 0x7F81D0
   (where Volvo's loader goes). Must end below 0x7FAC00, the top of the area
   Volvo's loader uses, so we stay clear of the PBL's stack. */
OUTPUT_ARCH(powerpc)
ENTRY(_start)
SECTIONS
{
    . = 0x7F81D0;
    .text   : { KEEP(*(.text.start)) *(.text*) }
    .rodata : { *(.rodata*) *(.sdata2*) }
    .data   : { *(.data*) *(.sdata*) }
    _image_end = .;
    .bss (NOLOAD) : ALIGN(4) { __bss_start = .; *(.sbss*) *(.bss*) *(COMMON) . = ALIGN(4); __bss_end = .; }
    /DISCARD/ : { *(.comment) *(.eh_frame*) *(.note*) *(.gnu.attributes) }
}
ASSERT(__bss_end <= 0x7FAC00, "fast loader too big: must end below 0x7FAC00")
