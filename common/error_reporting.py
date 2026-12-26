"""Allow only structural diagnostic data into approved error reporting."""


def scrub_error_event(event, hint):
    clean = {key: event[key] for key in ("event_id", "timestamp", "level", "platform", "environment", "release")
             if key in event}
    values = []
    for exception in event.get("exception", {}).get("values", []):
        frames = []
        for frame in exception.get("stacktrace", {}).get("frames", []):
            frames.append({key: frame[key] for key in ("module", "function", "lineno", "in_app") if key in frame})
        values.append({"type": exception.get("type", "Error"), "stacktrace": {"frames": frames}})
    if values:
        clean["exception"] = {"values": values}
    return clean
