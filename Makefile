# Makefile for ps3mca-fuse
#
# Dependencies (Debian/Ubuntu):
#   sudo apt install libfuse3-dev libusb-1.0-0-dev pkg-config build-essential
#
# Dependencies (Arch):
#   sudo pacman -S fuse3 libusb pkgconf base-devel
#
# Dependencies (Fedora):
#   sudo dnf install fuse3-devel libusb1-devel pkgconf gcc make

CC      := gcc
CFLAGS  := -Wall -Wextra -O2 -g -std=gnu11 -pthread \
           $(shell pkg-config --cflags fuse3) \
           $(shell pkg-config --cflags libusb-1.0)
LDFLAGS := $(shell pkg-config --libs fuse3) \
           $(shell pkg-config --libs libusb-1.0)

SRC_DIR := src
BUILD_DIR := build
TARGET  := ps3mca-fuse
TOOL    := ps3mca-cli

SOURCES := $(SRC_DIR)/main.c \
           $(SRC_DIR)/file_backend.c \
           $(SRC_DIR)/ps3mca_backend.c \
           $(SRC_DIR)/ecc.c \
           $(SRC_DIR)/superblock.c \
           $(SRC_DIR)/ps2fs_core.c \
           $(SRC_DIR)/ps2fs_ops.c \
           $(SRC_DIR)/cipher.c \
           $(SRC_DIR)/mecha_emu.c \
           $(SRC_DIR)/ini.c \
           $(SRC_DIR)/config.c \
           $(SRC_DIR)/util.c \
           $(SRC_DIR)/sha256.c \
           $(SRC_DIR)/ps1fs.c \
           $(SRC_DIR)/ps1_fuse.c

OBJECTS := $(SOURCES:$(SRC_DIR)/%.c=$(BUILD_DIR)/%.o)

# Everything but FUSE.
TOOL_OBJECTS := $(filter-out $(BUILD_DIR)/main.o $(BUILD_DIR)/ps2fs_ops.o $(BUILD_DIR)/ps1_fuse.o, $(OBJECTS)) \
                $(BUILD_DIR)/tool.o

.PHONY: all clean install check-deps

all: check-deps $(TARGET) $(TOOL)

check-deps:
	@pkg-config --exists fuse3 || (echo "ERROR: libfuse3-dev not found. See top of Makefile for install instructions." && exit 1)
	@pkg-config --exists libusb-1.0 || (echo "ERROR: libusb-1.0-dev not found. See top of Makefile for install instructions." && exit 1)

$(BUILD_DIR):
	mkdir -p $(BUILD_DIR)

$(BUILD_DIR)/%.o: $(SRC_DIR)/%.c $(wildcard $(SRC_DIR)/*.h $(SRC_DIR)/*.inc) | $(BUILD_DIR)
	$(CC) $(CFLAGS) -c $< -o $@

$(TARGET): $(OBJECTS)
	$(CC) $(OBJECTS) -o $(TARGET) $(LDFLAGS)

$(TOOL): $(TOOL_OBJECTS)
	$(CC) $(TOOL_OBJECTS) -o $(TOOL) -pthread $(shell pkg-config --libs libusb-1.0)

clean:
	rm -rf $(BUILD_DIR) $(TARGET) $(TOOL)

install: $(TARGET) $(TOOL)
	install -Dm755 $(TARGET) /usr/local/bin/$(TARGET)
	install -Dm755 $(TOOL) /usr/local/bin/$(TOOL)
	install -Dm644 udev/99-ps3mca.rules /etc/udev/rules.d/99-ps3mca.rules
	udevadm control --reload-rules
	@echo "Installed. Re-plug the PS3 Memory Card Adaptor to apply udev rules."
