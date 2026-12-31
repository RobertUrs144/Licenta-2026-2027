"""Two servos on a PCA9685. Registers and prescale formula: NXP PCA9685 datasheet, rev. 4."""

import time

from config import PanTiltConfig

CHANNELS = {"pan": 0, "tilt": 1}
SETTLE_S = 0.5  # chosen: time for a servo to arrive before it is released

MODE1, FIRST_CHANNEL, ALL_OFF_H, PRE_SCALE = 0x00, 0x06, 0xFD, 0xFE
SLEEP, AUTO_INCREMENT, FULL_OFF = 0x10, 0x20, 0x10
PRE_SCALE_50_HZ = round(25_000_000 / (4096 * 50)) - 1
TICK_US = (PRE_SCALE_50_HZ + 1) / 25  # the internal clock runs at a nominal 25 MHz


class PanTilt:
    """Moves one axis at a time. Servos get pulses only during a move, and none on open."""

    def __init__(self, config: PanTiltConfig):
        self._address, self._bus_number = config.address, config.i2c_bus
        self._limits = {
            "pan": (config.pan_min_us, config.pan_max_us),
            "tilt": (config.tilt_min_us, config.tilt_max_us),
        }
        self._bus = None

    def _write(self, register: int, value: int) -> None:
        self._bus.write_byte_data(self._address, register, value)

    def open(self) -> None:
        from smbus2 import SMBus

        self._bus = SMBus(self._bus_number)
        try:
            # First, because the chip keeps driving the servos after a crash of this program.
            self.release()
            self._write(MODE1, SLEEP | AUTO_INCREMENT)  # the prescaler can only be set during sleep
            self._write(PRE_SCALE, PRE_SCALE_50_HZ)
            self._write(MODE1, AUTO_INCREMENT)
            time.sleep(0.001)  # the oscillator needs up to 500 us
        except BaseException:
            bus, self._bus = self._bus, None
            bus.close()
            raise

    def move(self, axis: str, pulse_us: float) -> int:
        """Moves an axis, waits and releases it. Returns the pulse after limiting.

        Blocks for SETTLE_S, so never call it from the frame loop.
        """
        low, high = self._limits[axis]
        pulse = min(max(round(pulse_us), low), high)
        ticks = round(pulse / TICK_US)
        register = FIRST_CHANNEL + 4 * CHANNELS[axis]
        try:
            self._bus.write_i2c_block_data(self._address, register, [0, 0, ticks & 0xFF, ticks >> 8])
            time.sleep(SETTLE_S)
        finally:
            self.release()
        return pulse

    def release(self) -> None:
        """Stops the pulses to all servos."""
        self._write(ALL_OFF_H, FULL_OFF)

    def close(self) -> None:
        bus, self._bus = self._bus, None
        if bus is None:
            return
        try:
            bus.write_byte_data(self._address, ALL_OFF_H, FULL_OFF)
        finally:
            bus.close()
