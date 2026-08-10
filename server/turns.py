def is_current_entry(room, index: int) -> bool:
    return 0 <= index < len(room.history) and index == len(room.history) - 1
