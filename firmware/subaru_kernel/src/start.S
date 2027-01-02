! NoDiCE Subaru kernel -- entry stub (SH-2E, big-endian).
!
! The stock boot loader uploads this image to RAM at 0xFFFF3000 and jumps to
! its first instruction (this label). We set a stack below the boot loader's
! RAM, zero .bss, and call kernel_main(), which never returns.
!
! Stack at 0xFFFFBF00: inside on-chip RAM (0xFFFF0000..0xFFFFBFFF), above the
! kernel + its .bss, and clear of the flash microcode areas (0xFFFF1000/2000).

	.section .text.start, "ax"
	.global _start
	.align 2
_start:
	mov.l	sp_init, r15		! set stack pointer

	! zero .bss
	mov.l	bss_start, r1
	mov.l	bss_end, r2
	mov	#0, r0
bss_loop:
	cmp/hs	r2, r1			! r1 >= r2 ?
	bt	bss_done
	mov.l	r0, @r1
	bra	bss_loop
	add	#4, r1
bss_done:
	mov.l	main_addr, r3
	jsr	@r3			! kernel_main()
	nop
hang:
	bra	hang			! never reached
	nop

	.align 2
sp_init:	.long 0xFFFFBF00
bss_start:	.long __bss_start
bss_end:	.long __bss_end
main_addr:	.long _kernel_main
