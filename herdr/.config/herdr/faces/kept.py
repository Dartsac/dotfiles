"""What the updater keeps in files between its runs, and the name it keeps an agent's part under."""
import json
import os


def load_times(path):
    """The dictionary in a JSON file; empty when there is none to read."""
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_json(path, data):
    """Replace the file in one step."""
    with open(path + ".tmp", "w") as f:
        json.dump(data, f)
    os.replace(path + ".tmp", path)


def save_times(path, times):
    """Write the updater's times. A file that cannot be written costs only what a restart forgets."""
    try:
        write_json(path, times)
    except OSError:
        pass


def kept_as(agent):
    """The name an agent's times are kept under: its pane and its terminal. A
    new server hands out the same pane ids again, and the agent there then must
    not have the times of the one before it."""
    return " ".join(filter(None, (agent["pane_id"], agent.get("terminal_id"))))
