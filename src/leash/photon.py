"""
Photon feeders, over the RS-485 bus on the LumenPnP motherboard.

    feeder = lumen.photon.feeder(1)     # the feeder in slot 1, ready to use
    feeder.feed(4)                      # feeds 4 mm and waits until it is done
    feeder.feed(-2)                     # backward

You get at this through lumen.photon.
"""

import enum
import time

from .marlin import CommandRejected, LumenError

HOST = 0x00
BROADCAST = 0xFF


class Command(enum.IntEnum):
    GET_FEEDER_ID = 0x01
    INITIALIZE_FEEDER = 0x02
    GET_VERSION = 0x03
    MOVE_FEED_FORWARD = 0x04
    MOVE_FEED_BACKWARD = 0x05
    MOVE_FEED_STATUS = 0x06
    VENDOR_OPTIONS = 0xBF
    GET_FEEDER_ADDRESS = 0xC0
    IDENTIFY_FEEDER = 0xC1
    PROGRAM_FEEDER_FLOOR = 0xC2
    UNINITIALIZED_FEEDERS_RESPOND = 0xC3


class Status(enum.IntEnum):
    OK = 0x00
    WRONG_FEEDER_ID = 0x01
    COULDNT_REACH = 0x02
    UNINITIALIZED_FEEDER = 0x03
    FEEDING_IN_PROGRESS = 0x04
    FAIL = 0x05
    TIMEOUT = 0xFE
    UNKNOWN = 0xFF


STATUS_MEANING = {
    Status.WRONG_FEEDER_ID: "the UUID is not this feeder's",
    Status.COULDNT_REACH: "the feeder could not reach the position it was asked for",
    Status.UNINITIALIZED_FEEDER: "the feeder is not initialized. If it was, it has restarted since (reseated, or lost power)",
    Status.FAIL: "the feeder could not do it",
}

# Commands that are safe to send again when no answer came. A move is not one of
# them: if only the answer was lost, sending it again would feed twice.
SAFE_TO_REPEAT = {
    Command.GET_FEEDER_ID,
    Command.INITIALIZE_FEEDER,
    Command.GET_VERSION,
    Command.GET_FEEDER_ADDRESS,
}


class FeederError(LumenError):
    """A feeder command did not work. `status` is the feeder's answer, if it gave one."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class FeederSilent(FeederError):
    """The feeder did not answer."""


class Photon:
    """The feeder bus."""

    def __init__(self, send):
        self._send = send
        # The number in the next packet. A feeder's answer carries the same number.
        self.packetID = 0x00
        # How often a command that is safe to repeat is tried before giving up
        self.attempts = 3

    # ---- finding feeders ----

    def feeder(self, address=1):
        """The feeder at this address, initialized and ready to feed."""
        feeder = Feeder(self, address, self.getUUID(address))
        feeder.initialize()
        return feeder

    def scan(self, first=1, last=50):
        """Every feeder from address `first` to `last`, initialized and ready to feed."""
        found = []
        for address in range(first, last + 1):
            try:
                uuid = self.getUUID(address, attempts=1)
            except FeederSilent:
                continue
            feeder = Feeder(self, address, uuid)
            feeder.initialize()
            found.append(feeder)
        return found

    def getUUID(self, address, attempts=None):
        """The UUID of the feeder at this address, as hex text."""
        return self.request(address, Command.GET_FEEDER_ID, attempts=attempts)[:12].hex()

    def getAddress(self, uuid):
        """The address of the feeder with this UUID."""
        return self._exchange(BROADCAST, Command.GET_FEEDER_ADDRESS, bytes.fromhex(uuid))[0]

    def getUninitialized(self):
        """The UUID of a feeder that is waiting to be initialized, or None."""
        try:
            return self.request(BROADCAST, Command.UNINITIALIZED_FEEDERS_RESPOND)[:12].hex()
        except FeederSilent:
            return None

    def programFloor(self, uuid, address):
        """Writes a slot address into the feeder floor that this feeder sits in."""
        self.request(BROADCAST, Command.PROGRAM_FEEDER_FLOOR, bytes.fromhex(uuid) + bytes([address]))

    # ---- one command ----

    def request(self, address, command, payload=b"", attempts=None):
        """
        Sends one command to a feeder and returns the data in its answer, as bytes.

        Raises FeederSilent if nothing answers, and FeederError if the answer is
        damaged or says that the command failed.
        """
        return self._exchange(address, command, payload, attempts)[1]

    def _exchange(self, address, command, payload=b"", attempts=None):
        """Like request(), but returns (the address that answered, the data)."""
        tries = (attempts or self.attempts) if command in SAFE_TO_REPEAT else 1
        for attempt in range(tries):
            try:
                return self._exchangeOnce(address, command, bytes(payload))
            except FeederError as error:
                # An answer with a status in it is a real answer. Asking again won't change it.
                if error.status is not None or attempt == tries - 1:
                    raise
                time.sleep(0.15)

    def _exchangeOnce(self, address, command, payload):
        packetID = self.packetID
        self.packetID = (packetID + 1) & 0xFF
        header = bytes([address, HOST, packetID, len(payload) + 1])
        body = bytes([command]) + payload
        packet = header + bytes([crc8(header + body)]) + body

        who = "Feeders" if address == BROADCAST else f"Feeder {address}"
        what = f"{who}, {command.name} (packet {packetID})"
        try:
            lines = self._send(f"M485 {packet.hex()}")
        except CommandRejected as error:
            raise FeederError(f"{what}: {error}") from error

        # Marlin prints "rs485-reply: <hex>" or "rs485-reply: TIMEOUT". Before that it can
        # print "rs485-unexpected-packet: <hex>", which is a late answer to an earlier command.
        problem, silent = f"Marlin did not report an answer. It said: {lines}", False
        for line in lines:
            name, _, text = line.partition(":")
            if name.strip() != "rs485-reply":
                continue
            text = text.strip()
            if text == "TIMEOUT":
                problem, silent = "no answer from the feeder", True
                continue
            try:
                reply = bytes.fromhex(text)
            except ValueError:
                problem = f"the answer is not hex: {text!r}"
                continue
            wrong = _whatIsWrong(reply, address, packetID)
            if wrong:
                problem = f"{wrong}: {text}"
                continue
            status = reply[5]
            if status != Status.OK:
                raise FeederError(f"{what}: {_meaning(status)}", status)
            return reply[1], reply[6:]
        raise (FeederSilent if silent else FeederError)(f"{what}: {problem}")


class Feeder:
    """One feeder. Get one from lumen.photon.feeder(address)."""

    def __init__(self, photon, address, uuid):
        self._photon = photon
        self.address = address
        self.uuid = uuid

    def __repr__(self):
        return f"Feeder(address={self.address}, uuid={self.uuid})"

    def initialize(self):
        """Tells the feeder it may move. It forgets this when it loses power."""
        self._photon.request(self.address, Command.INITIALIZE_FEEDER, bytes.fromhex(self.uuid))

    def feed(self, mm, timeout=60):
        """
        Feeds this far and waits until the feeder says it is done. Negative is backward.

        One feed goes in steps of 0.1 mm, up to 25.5 mm. `timeout` is how many
        seconds the feeder may stay silent after the move should have finished.
        """
        self.waitForMove(self.startFeed(mm), timeout)

    def startFeed(self, mm):
        """Starts a feed without waiting. Returns the feeder's estimate of how long it takes, in seconds."""
        tenths = round(abs(mm) * 10)
        if not 1 <= tenths <= 255:
            raise ValueError(f"One feed is 0.1 to 25.5 mm, not {mm}")
        command = Command.MOVE_FEED_FORWARD if mm > 0 else Command.MOVE_FEED_BACKWARD
        answer = self._photon.request(self.address, command, bytes([tenths]))
        if len(answer) < 2:
            raise FeederError(f"Feeder {self.address} did not say how long the feed takes")
        return int.from_bytes(answer[:2], "big") / 1000

    def waitForMove(self, estimate, timeout=60):
        """
        Waits for a feed that startFeed() started.

        A feeder does not hear anything while it moves, so no answer is normal
        for a while. Only when it stays silent for `timeout` seconds after the
        move should have finished is that an error.
        """
        # The real move is often shorter than the estimate, so start asking halfway.
        time.sleep(estimate / 2)
        deadline = time.monotonic() + estimate / 2 + timeout
        while True:
            try:
                self._photon.request(self.address, Command.MOVE_FEED_STATUS)
                return
            except FeederError as error:
                if error.status not in (None, Status.FEEDING_IN_PROGRESS):
                    raise
                if time.monotonic() > deadline:
                    raise FeederSilent(
                        f"Feeder {self.address} stopped answering during a move. Last try: {error}"
                    ) from error
            time.sleep(0.05)

    def identify(self):
        """Blinks the feeder's light, and waits until it is done."""
        self._photon.request(BROADCAST, Command.IDENTIFY_FEEDER, bytes.fromhex(self.uuid))
        time.sleep(2)

    def getVersion(self):
        """The version of the Photon protocol that the feeder speaks."""
        return self._photon.request(self.address, Command.GET_VERSION)[0]

    def vendorOptions(self, options=b""):
        """Sends up to 20 bytes that only this make of feeder understands. Returns its 20 bytes."""
        return self._photon.request(self.address, Command.VENDOR_OPTIONS, bytes(options).ljust(20, b"\0"))


def crc8(data):
    """The checksum in every Photon packet (CRC-8/107)."""
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc ^= 0x1070 << 3
            crc <<= 1
    return (crc >> 8) & 0xFF


def _whatIsWrong(reply, address, packetID):
    """What is wrong with an answer packet, or None if it is good."""
    if len(reply) < 6:
        return "the answer is too short"
    if reply[4] != crc8(reply[:4] + reply[5:]):
        return "the answer has a wrong checksum"
    if reply[0] != HOST:
        return "the answer is not addressed to us"
    if address not in (reply[1], BROADCAST):
        return "the answer is from another feeder"
    if reply[2] != packetID:
        return "the answer is to an earlier command"
    if reply[3] != len(reply) - 5:
        return "the answer has a wrong length"
    return None


def _meaning(status):
    try:
        name = Status(status).name
    except ValueError:
        name = "unknown"
    meaning = STATUS_MEANING.get(status)
    return f"the feeder answered {name}" + (f", which means {meaning}" if meaning else f" (0x{status:02x})")
