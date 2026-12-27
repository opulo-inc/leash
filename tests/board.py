"""
A made-up LumenPnP motherboard with one feeder, for tests without a machine.

It answers on a pseudo terminal the way Marlin does. That includes the things that
trip up a simple reader: lines before the answer, "busy" lines during long
commands, and an "ok" that arrives a moment after the answer.
"""

import os
import pty
import re
import select
import threading
import time
import tty

from leash.photon import Command, Status, crc8

UUID = bytes(range(0x10, 0x1C))


class Feeder:
    def __init__(self):
        self.address = 1
        self.initialized = False
        self.silent = False
        self.moves = []
        self.moveSeconds = 0.02
        self.busyUntil = 0.0

    def answer(self, packet):
        """The answer to a packet as (status, data), or None for no answer."""
        if self.silent or packet[0] not in (self.address, 0xFF) or time.monotonic() < self.busyUntil:
            return None
        command, payload = packet[5], packet[6:]
        if command == Command.GET_FEEDER_ID:
            return Status.OK, UUID
        if command == Command.INITIALIZE_FEEDER:
            self.initialized = payload == UUID
            return (Status.OK if self.initialized else Status.WRONG_FEEDER_ID), UUID
        if command in (Command.MOVE_FEED_FORWARD, Command.MOVE_FEED_BACKWARD):
            if not self.initialized:
                return Status.UNINITIALIZED_FEEDER, UUID
            self.moves.append(payload[0] if command == Command.MOVE_FEED_FORWARD else -payload[0])
            # A feeder hears nothing while it moves
            self.busyUntil = time.monotonic() + self.moveSeconds
            return Status.OK, int(self.moveSeconds * 2000).to_bytes(2, "big")
        if command == Command.MOVE_FEED_STATUS:
            return Status.OK, b""
        if command == Command.GET_VERSION:
            return Status.OK, b"\x01"
        return None


class Board:
    def __init__(self):
        self.feeder = Feeder()
        self.commands = []
        self.position = dict.fromkeys("XYZAB", 0.0)
        self.relative = False
        self.outputs = {}               # M106 and M107, by index
        self.pressed = set()            # endstops
        self.badDrivers = set()
        self.pressure = {1: -100000, 2: 200000}
        self.homeSeconds = 0.0
        self.homingFails = False
        self.dead = False
        self.ignored = set()            # commands that get no answer at all
        self.okDelay = 0.0              # between an answer and its "ok"
        self.before = []                # printed before the next answer
        self._i2c = []
        self._i2cAddress = self._sensor = self._register = 0

        self._master, self._slave = pty.openpty()
        tty.setraw(self._slave)
        self.path = os.ttyname(self._slave)
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        self._thread.join()
        os.close(self._master)
        os.close(self._slave)

    def say(self, *lines):
        for line in lines:
            os.write(self._master, line.encode() + b"\n")

    def _run(self):
        buffer = b""
        while self._running:
            if not select.select([self._master], [], [], 0.02)[0]:
                continue
            buffer += os.read(self._master, 4096)
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                if line.strip() and not self.dead:
                    self._do(line.decode().strip())

    def _do(self, line):
        self.commands.append(line)
        word, _, rest = line.partition(" ")
        if word in self.ignored:
            return
        while self.before:
            self.say(self.before.pop(0))
        value = {k: float(v) if v else None for k, v in re.findall(r"([A-Z])(-?[\d.]+)?", rest)}

        if word == "M118":
            self.say("echo:" + rest[len("E1 "):])
        elif word == "M485":
            self._rs485(bytes.fromhex(rest))
        elif word in ("G90", "G91"):
            self.relative = word == "G91"
        elif word == "G0":
            for axis in self.position:
                if axis in value:
                    self.position[axis] = value[axis] + (self.position[axis] if self.relative else 0)
        elif word == "G28":
            until = time.monotonic() + self.homeSeconds
            while time.monotonic() < until:
                time.sleep(0.05)
                self.say("echo:busy: processing")
            if self.homingFails:
                self.say("Error:Homing Failed", "Error:Printer halted. kill() called!")
                self.dead = True
                return
            for axis in "XYZ":
                if axis in value or not value:
                    self.position[axis] = 0.0
        elif word == "M114":
            self.say(" ".join(f"{a}:{v:.2f}" for a, v in self.position.items()) + " Count X:99 Y:99 Z:99")
        elif word == "M115":
            self.say("FIRMWARE_NAME:Marlin MACHINE_TYPE:LumenPnP UUID:3d002f00-0c50", "Cap:EEPROM:1")
        elif word == "M119":
            self.say("Reporting endstop status")
            for name in ("x_min", "y_min", "z_min"):
                self.say(f"{name}: {'TRIGGERED' if name in self.pressed else 'open'}")
        elif word == "M122":
            for name in ("X", "Y", "Y2", "Z", "I", "J"):
                self.say(f"Testing {name} connection... {'Error: All LOW' if name in self.badDrivers else 'OK'}")
        elif word in ("M106", "M107"):
            self.outputs[int(value.get("P") or 0)] = word == "M106"
        elif word == "M260":
            self._i2cAddress = int(value.get("A") or self._i2cAddress)
            if "B" in value:
                self._i2c.append(int(value["B"]))
            if "S" in value:
                if self._i2cAddress == 112:
                    self._sensor = self._i2c[-1]
                elif len(self._i2c) == 1:
                    self._register = self._i2c[0]
                self._i2c = []
        elif word == "M261":
            pressure = self.pressure[self._sensor].to_bytes(3, "big", signed=True)
            data = {6: pressure[0], 7: pressure[1], 8: pressure[2], 9: 0x19, 10: 0x80}[self._register]
            self.say(f"echo:i2c-reply: from:109 bytes:1 data:{data:02X}")
        elif word not in ("M150", "M400", "M42", "M204"):
            self.say(f'echo:Unknown command: "{line}"')

        if self.okDelay:
            time.sleep(self.okDelay)
        self.say("ok")

    def _rs485(self, packet):
        answer = self.feeder.answer(packet)
        if answer is None:
            time.sleep(0.01)
            self.say("rs485-reply: TIMEOUT")
            return
        status, data = answer
        header = bytes([0, self.feeder.address, packet[2], len(data) + 1])
        body = bytes([status]) + data
        self.say("rs485-reply: " + (header + bytes([crc8(header + body)]) + body).hex().upper())
