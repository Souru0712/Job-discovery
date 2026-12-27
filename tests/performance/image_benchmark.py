"""Compare PostgreSQL images on inserts with foreign keys, in throwaway containers. Never touches the engine's database.

Run: python -m tests.performance.image_benchmark postgres:16.15-alpine postgres:16.15-trixie
"""
from __future__ import annotations

import json
import re
import statistics
import subprocess
import sys
import uuid

ROWS = 50_000
ROUNDS = 2
SETUP = """
CREATE TABLE parent (id bigint PRIMARY KEY);
CREATE TABLE child (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, a bigint REFERENCES parent, b bigint REFERENCES parent,
                    k text UNIQUE, t text CHECK (length(t) > 3));
INSERT INTO parent SELECT generate_series(1, 1000);
SET synchronous_commit = off;
"""
INSERT = f"INSERT INTO child (a, b, k, t) SELECT 1 + i % 1000, 1 + i % 997, gen_random_uuid()::text, repeat('x', 100) FROM generate_series(1, {ROWS}) i;\n"


def docker(*args: str, stdin: str | None = None) -> str:
    """Run a Docker command and return its output."""
    return subprocess.run(["docker", *args], input=stdin, capture_output=True, text=True, check=True).stdout


def measure(image: str) -> list[float]:
    """Return the seconds of three inserts, after one warm-up, in a new container."""
    name = f"engine-bench-{uuid.uuid4().hex[:8]}"
    docker("run", "-d", "--rm", "--name", name, "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "-e", "POSTGRES_INITDB_ARGS=--locale=C --encoding=UTF8", image)
    try:
        docker("exec", name, "sh", "-c", "for i in $(seq 120); do pg_isready -q -h 127.0.0.1 && exit 0; sleep 0.5; done; exit 1")
        output = docker("exec", "-i", name, "psql", "-U", "postgres", "-q", "-v", "ON_ERROR_STOP=1", stdin=SETUP + INSERT + "\\timing on\n" + INSERT * 3)
        return [float(ms) / 1000 for ms in re.findall(r"Time: ([\d.]+) ms", output)]
    finally:
        docker("stop", name)


def main() -> None:
    images = sys.argv[1:]
    times: dict[str, list[float]] = {image: [] for image in images}
    for _ in range(ROUNDS):
        for image in images:
            times[image] += measure(image)
    for image, values in times.items():
        print(json.dumps({"image": image, "rows": ROWS, "median_s": round(statistics.median(values), 2), "min_s": round(min(values), 2), "max_s": round(max(values), 2)}))


if __name__ == "__main__":
    main()
