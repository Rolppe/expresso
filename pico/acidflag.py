# Acid left in the boiler (descale.py). Own small module: main.py reads the flag at every boot, and importing
# descale.py there would take a contiguous heap block for nothing (V-4052).
import json

STATE_FILE = 'descale_state.json'


def load_acid_left(path=STATE_FILE):
    try:
        with open(path) as f:
            return bool(json.load(f).get('acid_left'))
    except (OSError, ValueError):
        return False


def save_acid_left(value, path=STATE_FILE):
    with open(path, 'w') as f:
        json.dump({'acid_left': bool(value)}, f)
