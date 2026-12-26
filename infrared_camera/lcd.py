"""The LCD's wiring and SPI settings, free of heavy imports so the boot splash can start fast."""

DC_PIN = 9  # BCM; low while sending a command, high while sending its parameters or pixels
BACKLIGHT_PIN = 19  # BCM
SPI_PORT = 0
SPI_CS = 1  # CE1
SPI_SPEED_HZ = 10000000
