import time

import pytest

from leash import CommandRejected, Lumen, MarlinHalted, MarlinTimeout, NotConnected


def test_home_waits_until_the_machine_is_done(board, lumen):
    board.homeSeconds = 0.3
    started = time.monotonic()
    lumen.home()
    assert time.monotonic() - started >= 0.3
    lumen.home("z")
    assert board.commands[-1] == "G28 Z"


def test_moves(board, lumen):
    lumen.goto(x=100, y=50.25, speed=600)
    assert board.commands[-1] == "G0 X100 Y50.25 F36000"
    lumen.moveBy(x=-5)
    assert board.commands[-1] == "G90"
    lumen.goto(a=90, b=-0.00001)
    assert lumen.getPosition() == {"x": 95, "y": 50.25, "z": 0, "a": 90, "b": 0}


def test_pumps(board, lumen):
    lumen.leftPump.on()
    lumen.rightPump.on()
    lumen.leftPump.off()
    assert board.outputs == {0: False, 1: False, 2: True, 3: True}
    assert lumen.leftPump.getPressure() == -100000
    assert lumen.rightPump.getPressure() == 200000
    assert lumen.leftPump.getTemperature() == 25.5


def test_lights(board, lumen):
    lumen.topLight.on("red")
    lumen.lights.on((1, 2, 3), brightness=100)
    lumen.bottomLight.off()
    assert board.commands[-3:] == [
        "M150 P255 R255 U0 B0 S1",
        "M150 P100 R1 U2 B3",
        "M150 P0 R0 U0 B0 S0",
    ]


def test_idle(board, lumen):
    lumen.leftPump.on()
    lumen.idle()
    assert not any(board.outputs.values())
    assert (board.position["X"], board.position["Y"], board.position["Z"]) == (220, 400, 31.5)


def test_checking_the_board(board, lumen):
    board.pressed = {"z_min"}
    board.badDrivers = {"Y2"}
    assert lumen.getEndstops() == {"x_min": False, "y_min": False, "z_min": True}
    assert lumen.getDrivers()["Y2"] == "Error: All LOW"
    assert lumen.getDrivers()["X"] == "OK"
    assert lumen.getUUID() == "3d002f00-0c50"


def test_refused_command_raises_and_the_next_one_works(lumen):
    with pytest.raises(CommandRejected, match="M9999"):
        lumen.send("M9999")
    assert lumen.getUUID() == "3d002f00-0c50"


def test_late_answer_is_not_taken_for_the_next_one(board, lumen):
    board.ignored = {"M42"}
    with pytest.raises(MarlinTimeout):
        lumen.send("M42 P1 S1", timeout=0.3)
    board.say("a late line", "ok")
    assert lumen.getEndstops()["z_min"] is False
    assert lumen.getUUID() == "3d002f00-0c50"


def test_failed_homing_says_so_from_then_on(board, lumen):
    board.homingFails = True
    with pytest.raises(MarlinHalted, match="Homing Failed"):
        lumen.home()
    with pytest.raises(MarlinHalted, match="needs a reset"):
        lumen.goto(x=1)


def test_close_switches_the_pumps_off(board, lumen):
    lumen.leftPump.on()
    lumen.topLight.on()
    lumen.close()
    lumen.close()
    time.sleep(0.05)
    assert not any(board.outputs.values())
    assert not board.commands[-1].startswith("M150")
    with pytest.raises(NotConnected):
        lumen.home()


def test_close_does_not_wait_for_a_busy_board(board, lumen):
    lumen.leftPump.on()
    board.homeSeconds = 1.0
    # An interrupted command: written, but its answer never read
    lumen._marlin.sendWithoutWaiting("G28")
    started = time.monotonic()
    lumen.close()
    assert time.monotonic() - started < 0.3

    # The next script waits for the old homing, and then gets its own answers
    with Lumen(port=board.path) as again:
        assert not any(board.outputs.values())
        assert again.getUUID() == "3d002f00-0c50"


def test_connect_says_what_is_wrong(board, lumen):
    with pytest.raises(NotConnected, match="another program"):
        Lumen(port=board.path).connect()
    with pytest.raises(NotConnected, match="could not be opened"):
        Lumen(port="/dev/does-not-exist").connect()


def test_log_function(board):
    messages = []
    lumen = Lumen(port=board.path, log=lambda level, message: messages.append((level, message)))
    lumen.connect()
    lumen.close()
    assert ("debug", "G90 -> ok") in messages
