# Runs the WiCAN Pro flash script on a PC, for tests/test_wican.py.
#
# Berry (the script language, MIT) is not part of NoDiCE: `make berry` fetches
# the exact version the WiCAN Pro firmware uses.
BERRY_URL    = https://github.com/berry-lang/berry.git
BERRY_COMMIT = bd9c93b65dfadddc27e3203fc04e60e986a0fa5f
OUT          = build
BERRY        = $(OUT)/berry

all: $(OUT)/berry_host

berry: $(BERRY)/src/berry.h

$(BERRY)/src/berry.h:
	mkdir -p $(BERRY)
	git -C $(BERRY) init -q
	git -C $(BERRY) fetch -q --depth 1 $(BERRY_URL) $(BERRY_COMMIT)
	git -C $(BERRY) -c advice.detachedHead=false checkout -q FETCH_HEAD
	# the WiCAN's settings: no files and no OS access from a script
	sed -i -e 's/^\(#define BE_USE_FILE_SYSTEM  *\)1/\10/' \
	       -e 's/^\(#define BE_USE_OS_MODULE  *\)1/\10/' $(BERRY)/default/berry_conf.h

$(OUT)/berry_host: berry_host.c $(BERRY)/src/berry.h
	$(MAKE) -s -C $(BERRY) prebuild
	cc -std=gnu99 -O2 -w -I$(BERRY)/src -I$(BERRY)/default -I$(BERRY)/generate -I$(BERRY) \
	    -o $@ berry_host.c $(BERRY)/src/*.c $(BERRY)/default/be_modtab.c \
	    $(BERRY)/default/be_port.c -lm -ldl

.PHONY: all berry
