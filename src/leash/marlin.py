"""
Talks G-code to a Marlin board over USB, one command at a time.

Every command goes through MarlinConnection.send(). It writes the command, reads
every line Marlin prints until "ok", and returns those lines. Nothing is left
unread, so one command's answer can never be taken for the next command's.

You normally don't use this directly. Lumen.send() is the way in.
"""

import time

import serial
from serial.tools import list_ports

from .errors import LeashError
from .log import logToPython

# The USB id of the LumenPnP motherboard
LUMEN_USB_ID = "0483:5740"

# Marlin prints "busy" every 2 s while a long command runs, so a board that has
# been silent for this long is not working on anything.
SILENCE_SECONDS = 10.0

# The longest a whole command may take. These wait for the machine to move.
COMMAND_SECONDS = 20.0
SLOW_COMMAND_SECONDS = {"G0": 60.0, "G1": 60.0, "G28": 120.0, "M400": 120.0}

# How long one read waits before the time limits are checked again
READ_SECONDS = 0.1


class LumenError(LeashError):
    """Anything that went wrong while using the LumenPnP."""


class NotConnected(LumenError):
    """The serial port is not open."""


class MarlinTimeout(LumenError):
    """Marlin did not finish a command in time."""


class MarlinHalted(LumenError):
    """Marlin has shut itself down (for example, homing failed). The board needs a reset."""


class CommandRejected(LumenError):
    """Marlin answered a command with an error. `lines` holds everything it printed."""

    def __init__(self, message, lines):
        super().__init__(message)
        self.lines = lines


class MarlinConnection:
    """The serial port, and the one way to send a command through it."""

    def __init__(self, log=logToPython):
        self._log = log
        self._port = None
        self._buffer = b""
        # True while a command has been written and its "ok" has not been read
        self._waiting = False
        self._halted = None             # why Marlin shut itself down, if it did
        self._sync_count = 0

    # ---- connecting ----

    @property
    def isOpen(self):
        return self._port is not None and self._port.is_open

    @property
    def inStep(self):
        """True when Marlin has answered everything it was sent."""
        return self.isOpen and not self._waiting

    def open(self, path=None):
        """
        Opens the board's port and checks that Marlin answers.

        Finds the board by its USB id, unless a path is given.
        """
        if self.isOpen:
            return
        problems = []
        for candidate in [path] if path else findBoards():
            try:
                # exclusive: OpenPnP or a second script can't share the port and take our answers
                self._port = serial.Serial(
                    candidate, 115200, timeout=READ_SECONDS, write_timeout=2, exclusive=True
                )
                self._buffer = b""
                # An earlier run may have been cancelled with commands still in the queue
                self._sync()
                self._log("debug", f"Connected to Marlin at {candidate}")
                return
            except serial.SerialException as error:
                problems.append(f"{candidate} could not be opened. Is another program using it? ({error})")
            except LumenError as error:
                problems.append(f"{candidate}: {error}")
            self.close()
        raise NotConnected(" ".join(problems) or _nothing_found())

    def close(self):
        if self._port is not None:
            self._port.close()
        self._port = None
        self._waiting = False
        self._halted = None

    # ---- sending ----

    def send(self, gcode, timeout=None):
        """
        Sends one command and returns what Marlin printed before "ok", as a list of lines.

        `timeout` is the longest the whole command may take, in seconds. Leave it
        out for a limit that suits the command. Commands that wait for the machine,
        like G28 and M400, return when the machine is done.
        """
        if not self.isOpen:
            raise NotConnected("Not connected to the LumenPnP")
        if self._halted:
            raise MarlinHalted(self._halted)
        if self._waiting:
            # The last command timed out or was interrupted. Its answer may still come.
            self._sync()

        gcode = gcode.strip()
        if timeout is None:
            timeout = _time_limit(gcode)
        self._write(gcode)
        lines, error = self._read_until_ok(gcode, timeout)
        if error:
            raise CommandRejected(f"Marlin refused {gcode!r}: {error}", lines)
        return lines

    def sendWithoutWaiting(self, gcode):
        """
        Writes a command and does not look at the answer.

        Only for switching things off when Marlin may be stuck. The next send()
        catches up on the answers first.
        """
        self._write(gcode)

    # ---- the details ----

    def _write(self, gcode):
        self._waiting = True
        try:
            self._port.write(gcode.encode() + b"\n")
        except (serial.SerialException, OSError) as error:
            raise self._unplugged(gcode, error) from error

    def _read_until_ok(self, gcode, timeout):
        """Returns (lines, error). `error` is Marlin's error line, or None."""
        started = heard = time.monotonic()
        lines, error = [], None
        while True:
            line = self._read_line(gcode)
            now = time.monotonic()
            if line is None:
                if now - heard > min(SILENCE_SECONDS, timeout):
                    raise MarlinTimeout(
                        f"Marlin said nothing for {now - heard:.0f} s after {gcode!r}.{_said(lines)}"
                    )
            else:
                heard = now
                lower = line.lower()
                if lower == "ok" or lower.startswith("ok "):
                    self._waiting = False
                    return lines, error
                if lower.startswith(("error:printer halted", "error:printer stopped", "error:watchdog")):
                    self._halted = f"Marlin shut down during {gcode!r} and needs a reset: " + " / ".join(
                        lines[-2:] + [line]
                    )
                    raise MarlinHalted(self._halted)
                if not lower.startswith(("echo:busy:", "busy:")):
                    lines.append(line)
                if lower.startswith(("error:", "echo:unknown command")):
                    error = error or line
            if now - started > timeout:
                raise MarlinTimeout(f"{gcode!r} was not done after {timeout:.0f} s.{_said(lines)}")

    def _read_line(self, gcode):
        """The next line without its line ending, or None if none came within READ_SECONDS."""
        while True:
            line, newline, rest = self._buffer.partition(b"\n")
            if newline:
                self._buffer = rest
                text = line.decode(errors="replace").strip()
                if text:
                    return text
                continue
            try:
                chunk = self._port.read(max(1, self._port.in_waiting))
            except (serial.SerialException, OSError) as error:
                raise self._unplugged(gcode, error) from error
            if not chunk:
                return None
            self._buffer += chunk

    def _sync(self):
        """
        Throws away late answers, so the next command starts clean.

        Has Marlin echo a unique word. Everything printed before that word
        belongs to earlier commands.
        """
        self._sync_count += 1
        word = f"in-step-{self._sync_count}-{int(time.monotonic() * 1000) % 100000}"
        # The empty line ends anything half written by an interrupted send
        self._write(f"\nM118 E1 {word}")
        started = heard = time.monotonic()
        while True:
            line = self._read_line("M118")
            now = time.monotonic()
            if line is None:
                if now - heard > SILENCE_SECONDS / 2:
                    raise MarlinTimeout("The port opens, but Marlin does not answer")
                continue
            heard = now
            if line.lower().startswith("error:printer halted"):
                raise MarlinHalted("Marlin has shut down and needs a reset: " + line)
            if line.endswith(word):
                self._read_until_ok("M118", COMMAND_SECONDS)
                return
            if now - started > SLOW_COMMAND_SECONDS["G28"]:
                raise MarlinTimeout("Marlin is still busy with an earlier command")

    def _unplugged(self, gcode, error):
        self.close()
        return NotConnected(f"Lost the USB connection to the LumenPnP during {gcode!r} ({error})")


def findBoards():
    """The serial ports that belong to a LumenPnP motherboard."""
    return [port for port, _name, hwid in sorted(list_ports.comports()) if LUMEN_USB_ID in hwid]


def _nothing_found():
    seen = [f"{port} ({name})" for port, name, hwid in sorted(list_ports.comports()) if "VID:PID" in hwid]
    return (
        f"No LumenPnP found on USB (looking for {LUMEN_USB_ID}). "
        f"USB serial ports seen: {', '.join(seen) or 'none'}"
    )


def _time_limit(gcode):
    word = gcode.split(maxsplit=1)[0].upper() if gcode else ""
    return SLOW_COMMAND_SECONDS.get(word, COMMAND_SECONDS)


def _said(lines):
    return f" Before that it said: {' / '.join(lines[-3:])}" if lines else ""
