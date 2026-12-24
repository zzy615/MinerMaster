"""Serializable process entry point, compatible with Windows spawn."""


def ping(payload: dict) -> dict:
    return {"status": "ok", "payload": payload}
