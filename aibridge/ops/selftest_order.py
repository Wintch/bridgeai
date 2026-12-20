#!/usr/bin/env python3
"""The start order of ops/run_selftests.sh: longest first, from the time each test took in the last run.

  selftest_order.py order  TIMES_FILE   test commands on stdin, one per line -> their indexes (0-based), one per line, in start order
  selftest_order.py record TIMES_FILE   "command<TAB>seconds" lines on stdin -> TIMES_FILE (replaced, written atomically)

Order: a test with no recorded time (a new one, or the first run) starts first, then the rest by their last time, longest first; ties keep
the list's order, so the same times always give the same order. A missing or unreadable TIMES_FILE, or a bad line in it, only means "no
time" for those tests. Why: the parallel part of the battery ends when its slowest test does, and the slowest ones (gate, upkeep, ~60-80 s)
sat in the middle or at the end of the list.
"""
import os, sys, tempfile


def load(path):
    times = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                name, sep, secs = line.rstrip("\n").rpartition("\t")
                if not sep or not name:
                    continue
                try:
                    times[name] = float(secs)
                except ValueError:
                    continue
    except OSError:
        pass
    return times


def order(names, times):
    new = float("inf")
    return sorted(range(len(names)), key=lambda i: (-times.get(names[i], new), i))


def record(path, lines):
    rows = []
    for line in lines:
        name, sep, secs = line.rstrip("\n").rpartition("\t")
        if sep and name and secs.strip().isdigit():
            rows.append(f"{name}\t{int(secs)}\n")
    if not rows:
        return
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".selftest-times.", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.writelines(rows)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main(argv):
    if len(argv) != 3 or argv[1] not in ("order", "record"):
        sys.exit(__doc__)
    if argv[1] == "order":
        names = sys.stdin.read().splitlines()
        print("\n".join(str(i) for i in order(names, load(argv[2]))))
    else:
        record(argv[2], sys.stdin.readlines())


if __name__ == "__main__":
    main(sys.argv)
