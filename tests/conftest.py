import pytest
from board import Board

from leash import Lumen


@pytest.fixture
def board():
    board = Board()
    yield board
    board.stop()


@pytest.fixture
def lumen(board):
    lumen = Lumen(port=board.path)
    lumen.connect()
    yield lumen
    lumen.close()
