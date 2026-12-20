"""Engine timings against a local seeder. Prints numbers; asserts nothing.

usage: uv run --no-sync python tests/bench/bench_engine.py [scenario ...]
scenarios: start seek hole prefetch switch close cpu  (default: all)
env: EP_MB (episode size, 48), PIECE_KB (1024), RATE_KB (seeder limit,
per-scenario default)

Compare before/after an engine change: run it on both and diff the output.
"""

import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/
import helpers  # noqa: E402  (isolates HOME/TEMP; before nyaatorrent)
from helpers import MB  # noqa: E402
from helpers.seeder import LocalSeeder, leech_session, make_offline  # noqa: E402

from nyaatorrent.streaming.engine import StreamSession  # noqa: E402

EP = int(os.environ.get("EP_MB", "48")) * MB
PIECE = int(os.environ.get("PIECE_KB", "1024")) * 1024
RATES = {
    "start": 2 * MB,
    "cpu": 50 * MB,
    "seek": 3 * MB,
    "prefetch": int(1.6 * MB),
    "switch": 2 * MB,
    "close": 1 * MB,
    "hole": 1 * MB,
}


def say(*a):
    print(f"[{time.monotonic() - T0:7.2f}s]", *a, flush=True)


class Bench:
    def __init__(self, scenario):
        rate = int(os.environ.get("RATE_KB", "0")) * 1024 or RATES[scenario]
        self.seeder = LocalSeeder(
            name="bench",
            files=tuple((f"ep{i}.mkv", EP) for i in (1, 2, 3)),
            rate=rate,
            piece=PIECE,
        )
        self.seed = {i: self.seeder.data(f"ep{i}.mkv") for i in (1, 2, 3)}
        self.ses = leech_session()
        self.out = helpers.fresh_dir(f"bench_{scenario}")
        self.s = self.open()
        self.stop = threading.Event()
        threading.Thread(target=self._health, daemon=True).start()

    def open(self):
        s = StreamSession(self.ses, self.seeder.magnet, str(self.out), prebuffer=5 * MB)
        while not s.has_metadata():
            time.sleep(0.05)
        self.videos = s.video_files()
        return s

    def _health(self):
        while not self.stop.is_set():
            try:
                self.s.check_health()
            except Exception as e:  # noqa: BLE001
                say("health error", e)
            time.sleep(0.5)

    def wait_ready(self, timeout=120):
        t = time.monotonic()
        while not self.s.prebuffer_status()[2]:
            if time.monotonic() - t > timeout:
                return float("nan")
            time.sleep(0.05)
        return time.monotonic() - t

    def read_all(self, offset, n, ep=1):
        got, pos = 0, offset
        while got < n:
            d = self.s.read(pos, min(256 * 1024, n - got))
            assert d == self.seed[ep][pos : pos + len(d)], "bad bytes"
            got += len(d)
            pos += len(d)

    def close(self):
        self.stop.set()
        self.s.close()
        self.seeder.close()


def start(b):
    t = time.monotonic()
    b.s.select(b.videos[0])
    say(f"RESULT start: select() {(time.monotonic() - t) * 1000:.1f} ms")
    say(f"RESULT start: prebuffer ready after {b.wait_ready():.2f}s")
    t = time.monotonic()
    b.read_all(0, 1 * MB)
    say(f"RESULT start: first MB read in {time.monotonic() - t:.2f}s")


def cpu(b):
    b.s.select(b.videos[0])
    while b.s.stats()["downloaded_pct"] < 100:
        time.sleep(0.2)
    b.s.set_duration(24 * 60 * 1000)
    c0, t0 = time.process_time(), time.monotonic()
    b.read_all(0, EP)
    say(
        f"RESULT cpu: read {EP // MB} MB in {time.monotonic() - t0:.2f}s, "
        f"cpu {time.process_time() - c0:.2f}s"
    )


def seek(b):
    b.s.select(b.videos[0])
    b.wait_ready()
    b.s.set_duration(24 * 60 * 1000)
    b.read_all(0, 2 * MB)
    for frac in (0.6, 0.3, 0.85):
        t = time.monotonic()
        b.read_all(int(EP * frac), 256 * 1024)
        say(f"RESULT seek {frac:.2f}: first bytes after {time.monotonic() - t:.2f}s")


def hole(b):
    b.s.select(b.videos[0])
    say(f"RESULT hole: ready after {b.wait_ready():.2f}s")
    b.read_all(0, 2 * MB)
    for frac in (0.25, 0.54):
        res = {}

        def jump(off=int(EP * frac), res=res):
            t = time.monotonic()
            b.read_all(off, 256 * 1024)
            res["t"] = time.monotonic() - t

        th = threading.Thread(target=jump)  # a new connection = a new thread
        th.start()
        th.join(120)
        say(f"RESULT hole: forward seek {frac:.2f}: {res.get('t', -1):.2f}s")


def prefetch(b):
    b.s.select(b.videos[0])
    b.wait_ready()
    bps = 1.2 * MB
    b.s.set_duration(int(EP / bps * 1000))
    b.s.prefetch(b.videos[1])
    pos, t0, worst = 0, time.monotonic(), 0.0
    while pos < min(40 * MB, EP):
        due = t0 + pos / bps
        if due > time.monotonic():
            time.sleep(due - time.monotonic())
        t = time.monotonic()
        pos += len(b.s.read(pos, 256 * 1024))
        worst = max(worst, time.monotonic() - t)
    late = time.monotonic() - (t0 + pos / bps)
    info = b.s._torrent_info()
    ep2 = b.s.handle.have_piece(info.map_file(b.videos[1].index, 0, 1).piece)
    say(
        f"RESULT prefetch: worst wait {worst:.2f}s, behind {late:.2f}s, ep2 start {ep2}"
    )


def switch(b):
    b.s.select(b.videos[0])
    b.wait_ready()
    res = {}

    def stuck():
        try:
            b.s.read(int(EP * 0.8), 256 * 1024)
            res["r"] = "returned"
        except Exception as e:  # noqa: BLE001
            res["r"] = type(e).__name__

    th = threading.Thread(target=stuck, daemon=True)
    th.start()
    time.sleep(0.5)
    b.s.select(b.videos[1])
    say(f"RESULT switch: ep2 ready after {b.wait_ready():.2f}s")
    th.join(5)
    say(f"RESULT switch: old read alive={th.is_alive()} result={res.get('r')}")


def close(b):
    b.s.select(b.videos[0])
    b.wait_ready()
    errs = []

    def rd():
        try:
            b.read_all(0, EP)
        except Exception as e:  # noqa: BLE001
            errs.append(type(e).__name__)

    ths = [threading.Thread(target=rd, daemon=True) for _ in range(3)]
    for th in ths:
        th.start()
    time.sleep(3)
    t = time.monotonic()
    b.s.close()
    for th in ths:
        th.join(10)
    say(
        f"RESULT close: {(time.monotonic() - t) * 1000:.0f} ms, "
        f"alive={[th.is_alive() for th in ths]} errors={errs}"
    )
    t = time.monotonic()
    b.s = b.open()
    say(f"RESULT close: re-open {(time.monotonic() - t) * 1000:.0f} ms")
    t = time.monotonic()
    b.s.select(b.videos[1])
    say(f"RESULT close: select() on re-open {(time.monotonic() - t) * 1000:.1f} ms")


SCENARIOS = {f.__name__: f for f in (start, seek, hole, prefetch, switch, close, cpu)}

if __name__ == "__main__":
    make_offline()
    T0 = time.monotonic()
    for name in sys.argv[1:] or list(SCENARIOS):
        say(f"== {name}")
        bench = Bench(name)
        try:
            SCENARIOS[name](bench)
        finally:
            bench.close()
