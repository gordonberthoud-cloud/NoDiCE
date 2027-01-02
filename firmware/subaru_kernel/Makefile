# NoDiCE Subaru kernel.
#   make sim           build the pretend ECU (needs a C compiler) -- what the tests drive
#   make check-target  compile the portable kernel AND the real SH7058 HAL for the chip
#   make frame-test    host test of the HCAN2 mailbox bit-packing helpers
#   make check         sim + frame-test + check-target (if sh-elf-gcc is present)
#
# The real-chip pieces live in src/hal_sh7058.c (SH7058 CAN controller, flash
# download-mode microcode, WDT) and src/sh7058_regs.h. check-target compiles
# both the portable kernel and that HAL for the SH-2E target (syntax/ABI/asm
# check). A final linked .bin at 0xFFFF3000 still needs a linker script; and
# NOTHING here has run on a chip -- see README.md.
OUT    = build

# SH7058 = SH-2E core, big-endian (the m2e multilib of sh-elf-gcc).
CROSS ?= sh-elf-
TCC    = $(CROSS)gcc
TCFLAGS = -m2e -mb -Os -ffreestanding -fno-builtin -fno-pic \
          -fno-stack-protector -Wall -Wextra -Werror -Isrc

HCC    = cc
HCFLAGS = -O2 -g -Wall -Wextra -Werror -Isrc

all: sim

sim: $(OUT)/subaru-kernel-sim

$(OUT)/subaru-kernel-sim: src/kernel.c sim/hal_sim.c src/hal.h src/protocol.h
	mkdir -p $(OUT)
	$(HCC) $(HCFLAGS) -o $@ src/kernel.c sim/hal_sim.c

frame-test: $(OUT)/frame-test
	$(OUT)/frame-test

$(OUT)/frame-test: sim/frame_test.c src/hcan2_frame.h
	mkdir -p $(OUT)
	$(HCC) $(HCFLAGS) -o $@ sim/frame_test.c

check-target: $(OUT)/kernel-sh7058.o $(OUT)/hal-sh7058.o

$(OUT)/kernel-sh7058.o: src/kernel.c src/hal.h src/protocol.h
	mkdir -p $(OUT)
	$(TCC) $(TCFLAGS) -c -o $@ src/kernel.c

$(OUT)/hal-sh7058.o: src/hal_sh7058.c src/hal.h src/protocol.h src/sh7058_regs.h src/hcan2_frame.h
	mkdir -p $(OUT)
	$(TCC) $(TCFLAGS) -c -o $@ src/hal_sh7058.c

# Link the real kernel image that runs at 0xFFFF3000 and is uploaded to the
# ECU. Output: build/subaru-kernel-7058.bin (flat binary). Also copies it to
# the package data dir so NoDiCE can upload it.
DATA = ../../nodice/data
kernel-bin: $(OUT)/subaru-kernel-7058.bin

$(OUT)/subaru-kernel-7058.bin: src/start.S src/kernel.c src/hal_sh7058.c src/kernel.ld \
                               src/hal.h src/protocol.h src/sh7058_regs.h src/hcan2_frame.h
	mkdir -p $(OUT) $(DATA)
	$(TCC) $(TCFLAGS) -c -o $(OUT)/start.o src/start.S
	$(TCC) $(TCFLAGS) -c -o $(OUT)/kernel-sh7058.o src/kernel.c
	$(TCC) $(TCFLAGS) -c -o $(OUT)/hal-sh7058.o src/hal_sh7058.c
	$(TCC) -m2e -mb -nostartfiles -nostdlib -T src/kernel.ld \
	    -o $(OUT)/subaru-kernel-7058.elf \
	    $(OUT)/start.o $(OUT)/kernel-sh7058.o $(OUT)/hal-sh7058.o -lgcc
	$(CROSS)objcopy -O binary $(OUT)/subaru-kernel-7058.elf $@
	cp $@ $(DATA)/subaru_kernel_sh7058.bin
	@echo "kernel image: $$($(CROSS)size -d $(OUT)/subaru-kernel-7058.elf | tail -1)"
	@echo "flat binary: $$(wc -c < $@) bytes -> $(DATA)/subaru_kernel_sh7058.bin"

# Run everything that works without a chip; only try check-target if the
# cross compiler is installed.
check: sim frame-test
	@if command -v $(TCC) >/dev/null 2>&1; then \
		$(MAKE) check-target && echo "check-target: built for SH7058"; \
	else \
		echo "check-target: skipped ($(TCC) not found)"; \
	fi

clean:
	rm -rf $(OUT)

.PHONY: all sim frame-test check-target kernel-bin check clean
