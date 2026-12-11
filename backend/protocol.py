import json

PROTOCOL_VERSION = 1
MAX_CONTROL_BYTES = 256


def parse_control(text: str) -> str | None:
    try:
        message = json.loads(text)
    except (ValueError, RecursionError):
        return None

    if not isinstance(message, dict) or message.keys() != {"version", "type"}:
        return None
    version, kind = message["version"], message["type"]
    if type(version) is not int or version != PROTOCOL_VERSION or kind not in ("ping", "stop"):
        return None
    return kind
