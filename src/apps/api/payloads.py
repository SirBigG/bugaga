import json


def json_object(value):
    try:
        parsed = json.loads(value)
    except TypeError, ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}
