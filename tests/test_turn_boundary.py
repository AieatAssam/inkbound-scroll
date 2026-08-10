import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from server.turns import is_current_entry


class Room:
    def __init__(self, history):
        self.history = history


assert is_current_entry(Room([{}]), 0)
assert not is_current_entry(Room([{}, {}]), 0)
assert not is_current_entry(Room([]), 0)
