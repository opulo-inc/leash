import threading

import pytest
from board import UUID

from leash import FeederError, FeederSilent


def test_feed(board, lumen):
    feeder = lumen.photon.feeder(1)
    assert feeder.uuid == UUID.hex()
    feeder.feed(4)
    feeder.feed(-2.5)
    assert board.feeder.moves == [40, -25]
    assert feeder.getVersion() == 1


def test_scan(lumen):
    assert [feeder.address for feeder in lumen.photon.scan(1, 5)] == [1]


def test_late_ok_is_not_taken_for_an_answer(board, lumen):
    board.okDelay = 0.0005
    feeder = lumen.photon.feeder(1)
    for _ in range(50):
        feeder.feed(1)
    assert board.feeder.moves == [10] * 50


def test_late_answers_to_earlier_commands_are_skipped(board, lumen):
    feeder = lumen.photon.feeder(1)
    board.before = ["rs485-unexpected-packet: 0001000DE3000026800B5055530420383037"]
    assert lumen.photon.getUUID(1, attempts=1) == feeder.uuid


def test_restarted_feeder_is_named_as_the_reason(board, lumen):
    feeder = lumen.photon.feeder(1)
    board.feeder.initialized = False
    with pytest.raises(FeederError, match="UNINITIALIZED_FEEDER"):
        feeder.feed(4)


def test_a_move_is_never_sent_twice(board, lumen):
    feeder = lumen.photon.feeder(1)
    board.feeder.silent = True
    before = len(board.commands)
    with pytest.raises(FeederSilent):
        feeder.feed(4)
    assert len(board.commands) - before == 1

    before = len(board.commands)
    with pytest.raises(FeederSilent):
        lumen.photon.getUUID(1)
    assert len(board.commands) - before == 3


def test_feeder_that_goes_silent_during_a_move(board, lumen):
    feeder = lumen.photon.feeder(1)
    board.feeder.moveSeconds = 0.2
    threading.Timer(0.1, lambda: setattr(board.feeder, "silent", True)).start()
    with pytest.raises(FeederSilent, match="stopped answering during a move"):
        feeder.feed(4, timeout=0.3)


@pytest.mark.parametrize("mm", [0, 0.01, 30, -30])
def test_impossible_distances(lumen, mm):
    with pytest.raises(ValueError):
        lumen.photon.feeder(1).feed(mm)
