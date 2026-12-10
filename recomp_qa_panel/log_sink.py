"""Independent bounded stdout/stderr sink; survives panel detach until producer EOF.

Only process console output rotates. Game recordings, captures and evidence files
are never pruned. No timers or process termination are involved.
"""
import os
import sys

LIMIT = 4 * 1024 * 1024
BACKUPS = 2


def consume(path, source, limit=LIMIT):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    stream = open(path, "ab", buffering=0)
    try:
        while True:
            block = source.read1(min(65536, limit))
            if not block:
                break
            if stream.tell() + len(block) > limit:
                stream.close()
                for n in range(BACKUPS, 0, -1):
                    old = path if n == 1 else f"{path}.{n-1}"
                    if os.path.exists(old):
                        os.replace(old, f"{path}.{n}")
                stream = open(path, "wb", buffering=0)
            stream.write(block)
    finally:
        stream.close()


if __name__ == "__main__":
    consume(sys.argv[1], sys.stdin.buffer)
