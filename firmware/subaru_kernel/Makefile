# NoDiCE Subaru kernel.
#   make sim           build the pretend ECU (needs a C compiler) -- what the tests drive
#   make check-target  compile the portable kernel for the real SH7058 (syntax/ABI check)
#
# The real-chip build (a linked .bin that runs at 0xFFFF3000) also needs
# src/hal_sh7058.c -- the SH7058 CAN controller and built-in flash microcode --
# which is not written yet (it needs the SH7058 hardware manual and a bench to
# verify, so it is not guessed). check-target proves the portable code builds
# for the target today; see README.md.
OUT    = build

# SH7058 = SH-2E core, big-endian (the m2e multilib of sh-elf-gcc).
CROSS ?= sh-elf-
TCC    = $(CROSS)gcc
TCFLAGS = -m2e -mb -Os -ffreestanding -fno-builtin -fno-pic \
          -fno-stack-protector -Wall -Wextra -Werror -Isrc

all: sim

sim: $(OUT)/subaru-kernel-sim

$(OUT)/subaru-kernel-sim: src/kernel.c sim/hal_sim.c src/hal.h src/protocol.h
	mkdir -p $(OUT)
	cc -O2 -g -Wall -Wextra -Werror -Isrc -o $@ src/kernel.c sim/hal_sim.c

check-target: $(OUT)/kernel-sh7058.o

$(OUT)/kernel-sh7058.o: src/kernel.c src/hal.h src/protocol.h
	mkdir -p $(OUT)
	$(TCC) $(TCFLAGS) -c -o $@ src/kernel.c

.PHONY: all sim check-target
