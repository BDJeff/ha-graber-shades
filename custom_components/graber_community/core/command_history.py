"""Observed successful command routes; contains no targets or replayable intent."""
import math

def decode_command_paths(value, allowed, now):
    if not isinstance(value, dict):
        return {}
    return {shade: {"source": row["source"], "at": row["at"]}
            for shade, row in value.items()
            if shade in allowed and isinstance(row, dict)
            and isinstance(row.get("source"), str) and row["source"]
            and len(row["source"]) <= 512 and not any(ord(c) < 32 for c in row["source"])
            and type(row.get("at")) in (int, float) and 0 < row["at"] <= now}

def record_successful_command(history, shade, source, at):
    row = decode_command_paths({shade: {"source": source, "at": at}}, {shade}, at)
    if not row:
        return False
    history[shade] = row[shade]
    return True
