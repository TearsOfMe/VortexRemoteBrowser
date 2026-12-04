CC      = /opt/ppc-amigaos/bin/ppc-amigaos-gcc
STRIP   = /opt/ppc-amigaos/bin/ppc-amigaos-strip
SDK     = /opt/ppc-amigaos/ppc-amigaos/SDK

# 1. Universal AmigaOS 4 PowerPC baseline (Compatible with ALL AmigaOS 4 machines:
# AmigaOne X5000, A1222/A1222+, Sam460, Sam440, G4, G3, Classic PPC, QEMU)
# STRICTLY NO -maltivec, NO -mabi=altivec, NO -mcpu=7450!
OPTIMIZE = -O2 -mcpu=powerpc \
           -fomit-frame-pointer -fno-strict-aliasing \
           -finline-functions -fweb -frename-registers $(DEBUG_CFLAGS)

# 2. Dedicated PowerPC G4 (7450) AltiVec build (Pegasos II G4, AmigaOne XE/SE G4)
OPTIMIZE_G4 = -O3 -mcpu=7450 -mtune=7450 -m32 -mhard-float -maltivec -mabi=altivec -mno-vsx \
              -fomit-frame-pointer -fno-strict-aliasing \
              -fno-math-errno -fno-trapping-math -ffp-contract=fast \
              -fsched-pressure -falign-functions=32 -falign-loops=32 \
              -finline-functions -fweb -frename-registers $(DEBUG_CFLAGS)

# 3. Dedicated AmigaOne X1000 (PA6T / PPC970-tuned 32-bit + AltiVec) build
# Note: Use -mcpu=7450 (pure 32-bit PPC + AltiVec ISA) with -mtune=970 (PA6T/970
# superscalar pipeline scheduling & 32-byte alignment). Avoid -mcpu=970 on GCC 15
# because it activates 64-bit ISA GCSE codegen paths that miscompile 32-bit loops
# (e.g., dropping initial register setup before IExec->RemHead in gui_tabs_rebuild).
OPTIMIZE_X1000 = -O3 -mcpu=7450 -mtune=970 -m32 -mhard-float -maltivec -mabi=altivec -mno-vsx \
                 -fomit-frame-pointer -fno-strict-aliasing \
                 -fno-math-errno -fno-trapping-math -ffp-contract=fast \
                 -fsched-pressure -falign-functions=32 -falign-loops=32 \
                 -finline-functions -fweb -frename-registers $(DEBUG_CFLAGS)

ifeq ($(DEBUG),1)
  DEBUG_CFLAGS = -DDEBUG -g
else
  DEBUG_CFLAGS = -DNDEBUG
endif

INCLUDES = -I../common \
           -I./src \
           -I../sdk_va \
           -I$(SDK)/include/include_h \
           -I$(SDK)/include/netinclude \
           -I$(SDK)/local/common/include \
           -I$(SDK)/local/newlib/include

CFLAGS       = $(OPTIMIZE) -Wall -Wno-deprecated-declarations -finput-charset=UTF-8 -fexec-charset=ISO-8859-1 $(INCLUDES)
CFLAGS_G4    = $(OPTIMIZE_G4) -Wall -Wno-deprecated-declarations -finput-charset=UTF-8 -fexec-charset=ISO-8859-1 $(INCLUDES)
CFLAGS_X1000 = $(OPTIMIZE_X1000) -Wall -Wno-deprecated-declarations -finput-charset=UTF-8 -fexec-charset=ISO-8859-1 $(INCLUDES)

LDFLAGS = -L../sdk_va -L$(SDK)/local/newlib/lib -lavcodec -lavutil -lva -llz4 -ljpeg -lauto

SRCS_COMMON = src/net.c src/renderer.c src/favorites.c src/download.c src/audio.c src/prefs.c src/clipboard.c src/passwords.c src/locale_strings.c
SRCS_ALL    = src/main.c src/gui.c src/gui_prefs.c src/gui_passwords.c src/gui_download.c $(SRCS_COMMON)
HDRS_ALL    = $(wildcard src/*.h ../common/*.h)

# Universal objects (100% pure scalar PowerPC ABI — zero -mabi=altivec mismatch on any OS4 machine)
OBJS_UNIVERSAL = $(SRCS_ALL:.c=.o)

# Dedicated G4 AltiVec objects
OBJS_G4_DIR = obj_g4
OBJS_G4     = $(patsubst src/%.c,$(OBJS_G4_DIR)/%.o,$(SRCS_ALL)) $(OBJS_G4_DIR)/renderer_altivec.o

# Dedicated X1000 (PA6T) AltiVec objects
OBJS_X1000_DIR = obj_x1000
OBJS_X1000     = $(patsubst src/%.c,$(OBJS_X1000_DIR)/%.o,$(SRCS_ALL)) $(OBJS_X1000_DIR)/renderer_altivec.o

TARGET_UNIVERSAL = VortexRemoteBrowser
TARGET_G4        = VortexRemoteBrowser-G4
TARGET_X1000     = VortexRemoteBrowser-X1000

all: catalogs $(TARGET_UNIVERSAL) $(TARGET_G4) $(TARGET_X1000)

catalogs:
	@mkdir -p catalogs/english catalogs/german catalogs/deutsch catalogs/french catalogs/francais catalogs/italian catalogs/italiano catalogs/spanish catalogs/espanol
	flexcat catalogs/VortexRemoteBrowser.cd catalogs/english/VortexRemoteBrowser.ct CATALOG=catalogs/english/VortexRemoteBrowser.catalog NOOPTIM
	flexcat catalogs/VortexRemoteBrowser.cd catalogs/german/VortexRemoteBrowser.ct CATALOG=catalogs/german/VortexRemoteBrowser.catalog NOOPTIM
	flexcat catalogs/VortexRemoteBrowser.cd catalogs/deutsch/VortexRemoteBrowser.ct CATALOG=catalogs/deutsch/VortexRemoteBrowser.catalog NOOPTIM
	flexcat catalogs/VortexRemoteBrowser.cd catalogs/french/VortexRemoteBrowser.ct CATALOG=catalogs/french/VortexRemoteBrowser.catalog NOOPTIM
	flexcat catalogs/VortexRemoteBrowser.cd catalogs/francais/VortexRemoteBrowser.ct CATALOG=catalogs/francais/VortexRemoteBrowser.catalog NOOPTIM
	flexcat catalogs/VortexRemoteBrowser.cd catalogs/italian/VortexRemoteBrowser.ct CATALOG=catalogs/italian/VortexRemoteBrowser.catalog NOOPTIM
	flexcat catalogs/VortexRemoteBrowser.cd catalogs/italiano/VortexRemoteBrowser.ct CATALOG=catalogs/italiano/VortexRemoteBrowser.catalog NOOPTIM
	flexcat catalogs/VortexRemoteBrowser.cd catalogs/spanish/VortexRemoteBrowser.ct CATALOG=catalogs/spanish/VortexRemoteBrowser.catalog NOOPTIM
	flexcat catalogs/VortexRemoteBrowser.cd catalogs/espanol/VortexRemoteBrowser.ct CATALOG=catalogs/espanol/VortexRemoteBrowser.catalog NOOPTIM

$(TARGET_UNIVERSAL): $(OBJS_UNIVERSAL)
	$(CC) $(OBJS_UNIVERSAL) -o $(TARGET_UNIVERSAL) $(LDFLAGS)
	$(STRIP) -s -R.comment -R.note $(TARGET_UNIVERSAL) -o $(TARGET_UNIVERSAL).stripped

src/%.o: src/%.c $(HDRS_ALL)
	$(CC) $(CFLAGS) -c $< -o $@

$(OBJS_G4_DIR):
	mkdir -p $(OBJS_G4_DIR)

$(OBJS_G4_DIR)/%.o: src/%.c $(HDRS_ALL) | $(OBJS_G4_DIR)
	$(CC) $(CFLAGS_G4) -c $< -o $@

$(TARGET_G4): $(OBJS_G4)
	$(CC) $(OBJS_G4) -o $(TARGET_G4) $(LDFLAGS)
	$(STRIP) -s -R.comment -R.note $(TARGET_G4) -o $(TARGET_G4).stripped

$(OBJS_X1000_DIR):
	mkdir -p $(OBJS_X1000_DIR)

$(OBJS_X1000_DIR)/%.o: src/%.c $(HDRS_ALL) | $(OBJS_X1000_DIR)
	$(CC) $(CFLAGS_X1000) -c $< -o $@

$(TARGET_X1000): $(OBJS_X1000)
	$(CC) $(OBJS_X1000) -o $(TARGET_X1000) $(LDFLAGS)
	$(STRIP) -s -R.comment -R.note $(TARGET_X1000) -o $(TARGET_X1000).stripped

clean:
	rm -rf src/*.o $(OBJS_G4_DIR) $(OBJS_X1000_DIR) obj_altivec $(TARGET_UNIVERSAL) $(TARGET_UNIVERSAL).stripped $(TARGET_G4) $(TARGET_G4).stripped $(TARGET_X1000) $(TARGET_X1000).stripped VortexRemoteBrowser-AltiVec VortexRemoteBrowser-AltiVec.stripped

.PHONY: all clean catalogs
