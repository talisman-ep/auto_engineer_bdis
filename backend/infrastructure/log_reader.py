"""Останні рядки з файлів логів усіх сервісів із фільтром за рівнем і текстом."""
import re
from pathlib import Path

LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3}) \| (\w+) \| ([^|]+) \| (.*)$")
TAIL_BYTES = 400_000


def read_logs(folder: Path, level: str = "DEBUG", text: str = "", limit: int = 200) -> list[dict]:
    rows = []
    minimum, needle = LEVELS.get(level, 10), text.lower()
    for path in folder.glob("*.log"):
        try:
            with path.open("rb") as file:
                file.seek(0, 2)
                file.seek(max(0, file.tell() - TAIL_BYTES))
                content = file.read().decode("utf-8", errors="replace")
        except OSError:
            continue
        for line in content.splitlines():
            match = LINE.match(line)
            if not match:
                continue
            time, row_level, name, message = match.groups()
            if LEVELS.get(row_level, 0) >= minimum and needle in f"{name} {message}".lower():
                rows.append({"time": time, "level": row_level, "name": name, "message": message})
    rows.sort(key=lambda row: row["time"])
    return rows[-limit:]
