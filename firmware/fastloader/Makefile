# NoDiCE fast loader.  `make` builds the ECU image; `make sim` the pretend ECU;
# `make install` copies the image into NoDiCE (nodice/data/fastloader/).
CROSS   ?= powerpc-linux-gnu-
CC       = $(CROSS)gcc
OBJCOPY  = $(CROSS)objcopy
CFLAGS   = -mcpu=505 -mbig -msoft-float -msdata=none -G 0 -Os -ffreestanding \
           -fno-builtin -fno-tree-loop-distribute-patterns -fno-pic -fno-pie \
           -fno-delete-null-pointer-checks -Wno-array-bounds -fno-stack-protector -fno-asynchronous-unwind-tables -Wall -Wextra -Werror
OUT      = build
IMAGE    = ../../nodice/data/fastloader/p1_me9_fastloader.bin

all: $(OUT)/fastloader.bin

$(OUT)/fastloader.elf: src/start.S src/loader.c src/spi_eeprom.c src/hal_mpc5xx.c src/hal.h src/protocol.h src/link.ld
	mkdir -p $(OUT)
	$(CC) $(CFLAGS) -nostdlib -no-pie -Wl,-T,src/link.ld -Wl,--build-id=none \
	    -Wl,-Map,$(OUT)/fastloader.map -Wl,--no-warn-rwx-segments \
	    -o $@ src/start.S src/loader.c src/spi_eeprom.c src/hal_mpc5xx.c -lgcc

$(OUT)/fastloader.bin: $(OUT)/fastloader.elf
	$(OBJCOPY) -O binary -j .text -j .rodata -j .data $< $@
	@echo "image: $$(stat -c %s $@) bytes"

install: $(OUT)/fastloader.bin
	mkdir -p $(dir $(IMAGE))
	cp $< $(IMAGE)

sim: $(OUT)/fastloader-sim

$(OUT)/fastloader-sim: src/loader.c src/spi_eeprom.c sim/hal_sim.c src/hal.h src/protocol.h
	mkdir -p $(OUT)
	cc -O2 -g -Wall -Wextra -Werror -Isrc -o $@ src/loader.c src/spi_eeprom.c sim/hal_sim.c

.PHONY: all install sim
