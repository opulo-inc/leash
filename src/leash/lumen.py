"""
The LumenPnP, as one object.

    from leash import Lumen

    lumen = Lumen()
    lumen.connect()

    lumen.home()
    lumen.goto(x=100, y=50)
    lumen.goto(z=20, speed=50)
    lumen.finishMoves()

    lumen.topLight.on("white")
    lumen.leftPump.on()
    lumen.sleep(1)
    print(lumen.leftPump.getPressure())
    lumen.idle()

    feeder = lumen.photon.feeder(1)
    feeder.feed(4)

    lumen.send("M906 B300")             # any other G-code
    lumen.close()

Every call either works or raises a LeashError that says what went wrong.
Distances are in mm and speeds in mm per second.
"""

import re
import time

from .camera import Camera
from .log import logToPython
from .marlin import LumenError, MarlinConnection
from .photon import Photon

COLORS = {
    "white": (255, 255, 255),
    "red": (255, 0, 0),
    "green": (0, 255, 0),
    "blue": (0, 0, 255),
}


class Lumen:

    # Z where both nozzles are at the same height
    SAFE_Z = 31.5
    # Where idle() leaves the head
    PARK_X, PARK_Y = 220, 400

    def __init__(self, port=None, log=None):
        """
        `port` is the serial port. Without one, the motherboard is found by its USB id.

        `log` is called with a level ("debug", "info", "warning" or "error") and a
        message. Without one, messages go to Python's logging, under "leash".
        """
        self.port = port
        self._log = log or logToPython
        # The speed for moves that don't give one
        self.speed = 583
        self._marlin = MarlinConnection(log=self._log)

        self.leftPump = Pump(self, "left", pump=0, valve=1, sensor=1)
        self.rightPump = Pump(self, "right", pump=2, valve=3, sensor=2)

        self.topLight = Light(self, " S1")
        self.bottomLight = Light(self, " S0")
        self.lights = Light(self, "")

        self.photon = Photon(self.send)

        # Neither camera is opened until you call its connect()
        self.topCamera = Camera("LumenPnP Top", log=self._log)
        self.bottomCamera = Camera("LumenPnP Bottom", log=self._log)

    # ---- connecting ----

    def connect(self):
        """Finds the motherboard on USB and connects to it."""
        self._marlin.open(self.port)
        self.send("G90")

    def isConnected(self):
        return self._marlin.isOpen

    def close(self):
        """
        Pumps and valves off, then lets go of the port and the cameras.

        The ring lights stay the way they are, so a script can leave them green or
        red to show a result. It is safe to call this more than once, and at any
        time, even while the machine is still moving.
        """
        self.topCamera.close()
        self.bottomCamera.close()
        if not self._marlin.isOpen:
            return
        # If the last command was interrupted, Marlin may still be busy with it. Then
        # this only writes the commands, so a hung board can't hold up the close.
        for index in range(4):
            try:
                if self._marlin.inStep:
                    self._marlin.send(f"M107 P{index}", timeout=1)
                else:
                    self._marlin.sendWithoutWaiting(f"M107 P{index}")
            except LumenError:
                pass
        self._marlin.close()

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *_):
        self.close()

    # ---- G-code ----

    def send(self, gcode, timeout=None):
        """
        Sends one line of G-code, waits for Marlin's "ok", and returns the lines it printed.

        A move counts as done when it is queued. Use finishMoves() to wait for
        the machine to stop. `timeout` is in seconds. Without one, the limit
        suits the command.
        """
        lines = self._marlin.send(gcode, timeout)
        self._log("debug", f"{gcode} -> {' | '.join(lines) or 'ok'}")
        return lines

    # ---- moving ----

    def home(self, axes="XYZ"):
        """Homes, and waits until it is done. home("Z") homes only Z."""
        self.send("G90")
        self.send("G28" if set(axes.upper()) == set("XYZ") else "G28 " + " ".join(axes.upper()))

    def goto(self, x=None, y=None, z=None, a=None, b=None, speed=None):
        """Moves to a position. A and B are the left and right nozzle, in degrees."""
        self._move({"X": x, "Y": y, "Z": z, "A": a, "B": b}, speed)

    def moveBy(self, x=None, y=None, z=None, a=None, b=None, speed=None):
        """Moves this far from where it is now."""
        self.send("G91")
        try:
            self._move({"X": x, "Y": y, "Z": z, "A": a, "B": b}, speed)
        finally:
            self.send("G90")

    def _move(self, axes, speed):
        words = [f"{axis}{_number(value)}" for axis, value in axes.items() if value is not None]
        if words:
            self.send(f"G0 {' '.join(words)} F{_number((speed or self.speed) * 60)}")

    def finishMoves(self):
        """Waits until the machine has stopped."""
        self.send("M400")

    def sleep(self, seconds):
        """Waits until the machine has stopped, and then this much longer."""
        self.finishMoves()
        time.sleep(seconds)

    def safeZ(self):
        """Both nozzles up, safe for moving around."""
        self.goto(z=self.SAFE_Z)

    def idle(self):
        """Pumps and lights off, nozzles up, head out of the way."""
        self.leftPump.off()
        self.rightPump.off()
        self.lights.off()
        self.safeZ()
        self.goto(x=self.PARK_X, y=self.PARK_Y)

    def getPosition(self):
        """Where the last move ends, like {"x": 100.0, "y": 50.0, "z": 31.5, "a": 0.0, "b": 0.0}."""
        for line in self.send("M114"):
            # "X:100.00 Y:50.00 ... Count X:16000 ...". The part after Count is in motor steps.
            found = re.findall(r"([A-Z]):(-?\d+(?:\.\d+)?)", line.split("Count")[0])
            if found:
                return {axis.lower(): float(value) for axis, value in found}
        raise LumenError("Marlin did not report a position")

    # ---- checking the board ----

    def getEndstops(self):
        """Which endstops are pressed, like {"x_min": False, "z_min": True}."""
        found = {}
        for line in self.send("M119"):
            name, colon, state = line.partition(":")
            if colon and state.strip() in ("open", "TRIGGERED"):
                found[name.strip()] = state.strip() == "TRIGGERED"
        return found

    def getDrivers(self):
        """The answer of every motor driver, like {"X": "OK", "Y2": "Error: All LOW"}."""
        found = {}
        for line in self.send("M122", timeout=30):
            match = re.search(r"Testing (\S+) connection\.\.\. (.*)", line)
            if match:
                found[match[1]] = match[2].strip()
        return found

    def getFirmware(self):
        """Marlin's description of itself."""
        return "\n".join(self.send("M115"))

    def getUUID(self):
        """The motherboard's own id, or None if the firmware does not report one."""
        match = re.search(r"UUID:(\S+)", self.getFirmware())
        return match[1] if match else None

    def setPin(self, pin, value):
        """Sets one of the chip's pins, 0 to 255."""
        self.send(f"M42 P{pin} S{value}")


class Pump:
    """One nozzle's pump, valve and vacuum sensor. Use lumen.leftPump and lumen.rightPump."""

    MUX, SENSOR = 112, 109          # addresses on the I2C bus

    def __init__(self, lumen, name, pump, valve, sensor):
        self._lumen = lumen
        self._name = name
        self._pump, self._valve, self._sensor = pump, valve, sensor

    def on(self):
        """Pump on and valve open, so the nozzle sucks."""
        self._lumen.send(f"M106 P{self._pump} S255")
        self._lumen.send(f"M106 P{self._valve} S255")

    def off(self):
        self._lumen.send(f"M107 P{self._pump}")
        self._lumen.send(f"M107 P{self._valve}")

    def getPressure(self):
        """The vacuum sensor's raw reading. More vacuum is a lower number."""
        self._measure()
        return self._readSigned(6, 7, 8)

    def getTemperature(self):
        """The vacuum sensor's temperature, in degrees Celsius."""
        self._measure()
        return self._readSigned(9, 10) / 256

    def _measure(self):
        send = self._lumen.send
        # Both sensors have the same address, so connect only this one to the bus
        send(f"M260 A{self.MUX} B{self._sensor} S1")
        # Write 0x0A to register 0x30: measure pressure and temperature once
        for gcode in (f"M260 A{self.SENSOR}", "M260 B48", "M260 B10", "M260 S1"):
            send(gcode)
        time.sleep(0.03)

    def _readSigned(self, *registers):
        """Reads these registers as one signed number, highest byte first."""
        return int.from_bytes(bytes(self._readRegister(r) for r in registers), "big", signed=True)

    def _readRegister(self, register):
        lines = []
        for _ in range(3):
            self._lumen.send(f"M260 A{self.SENSOR} B{register} S1")
            lines = self._lumen.send(f"M261 A{self.SENSOR} B1 S1")
            match = re.search(r"data:\s*([0-9a-fA-F]{2})", " ".join(lines))
            if match:
                return int(match[1], 16)
            time.sleep(0.05)
        raise LumenError(f"The {self._name} vacuum sensor does not answer. Marlin said: {lines}")


class Light:
    """A ring light. Use lumen.topLight, lumen.bottomLight, or lumen.lights for both."""

    def __init__(self, lumen, strip):
        self._lumen = lumen
        self._strip = strip

    def on(self, color="white", brightness=255):
        """`color` is "white", "red", "green", "blue", or (red, green, blue) from 0 to 255."""
        r, g, b = COLORS[color] if isinstance(color, str) else color
        self._lumen.send(f"M150 P{brightness} R{r} U{g} B{b}{self._strip}")

    def off(self):
        self._lumen.send(f"M150 P0 R0 U0 B0{self._strip}")


def _number(value):
    """A number the way G-code wants it: no exponent, no trailing zeros."""
    return f"{round(value, 4) + 0.0:.4f}".rstrip("0").rstrip(".")
