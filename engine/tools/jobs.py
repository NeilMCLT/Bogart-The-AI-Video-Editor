#!/usr/bin/env python3
"""Keep the computer usable: one heavy job at a time, watched, and nothing left running.

engine/run jobs my_script.py [options]     run a script of your own under the same care

Every heavy tool starts through run() below. A second job waits for the first one. While a job
works, the memory and the FFmpeg processes of everything it started are counted. A job that goes
over the limit is stopped with a message, and whatever it leaves open is closed at the end.
BOGART_MEMORY_GB and BOGART_MAX_FFMPEG change the limits for one job.
"""
import contextlib
import ctypes
import fcntl
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

LOCK = Path(os.environ.get("BOGART_LOCK", Path.home() / ".cache/bogart/heavy.lock"))
INSIDE = "BOGART_JOB"  # set for a job and all it starts, so a tool inside a job never waits for it
MAX_FFMPEG = int(os.environ.get("BOGART_MAX_FFMPEG", 8))
GB = 2 ** 30


def memory():
    """The memory of this computer, in bytes."""
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")


def limit():
    """What one job may use: 60% of the computer, so the rest stays usable."""
    own = os.environ.get("BOGART_MEMORY_GB")
    return float(own) * GB if own else memory() * 0.6


def footprint(pid):
    """Memory of one process as Activity Monitor counts it, compressed memory included."""
    try:
        info = (ctypes.c_uint64 * 12)()  # rusage_info_v0: 16 bytes of id, then the numbers
        if ctypes.CDLL("/usr/lib/libproc.dylib").proc_pid_rusage(pid, 0, info) == 0:
            return info[9]
    except (OSError, AttributeError):
        pass
    return 0


def family(group, known=None):
    """{process id: program} for a job: its process group and all that came from it."""
    known = known or {}
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,pgid=,stat=,comm="], capture_output=True,
                         text=True).stdout
    rows = [line.split(None, 4) for line in out.splitlines()]
    rows = [(int(r[0]), int(r[1]), int(r[2]), r[4]) for r in rows if len(r) == 5 and r[3][0] != "Z"]
    found = {pid: name for pid, _, pgid, name in rows
             if pgid == group or known.get(pid) == os.path.basename(name)}
    while more := {pid: name for pid, parent, _, name in rows
                   if parent in found and pid not in found}:
        found |= more
    return {pid: os.path.basename(name) for pid, name in found.items()}


def close(group, known):
    """Stop a job and everything it started: ask first, then insist.

    known: what was seen earlier, for a program whose own starter is already gone.
    """
    for sign, seconds in ((signal.SIGTERM, 3), (signal.SIGKILL, 2)):
        left = set(family(group, known))
        for pid in left:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, sign)
        end = time.monotonic() + seconds
        while (left := {p for p in left if alive(p)}) and time.monotonic() < end:
            time.sleep(0.1)
        if not left:
            return


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


@contextlib.contextmanager
def turn(what):
    """Wait until no other heavy job runs. The system frees the lock when a job ends or crashes."""
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCK, "a+") as f:
        told = False
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if not told:
                    f.seek(0)
                    print(f"{what}: waiting, another heavy job is running "
                          f"({f.read().strip() or 'unknown'}). It starts by itself after that.",
                          file=sys.stderr, flush=True)
                    told = True
                time.sleep(1)
        f.seek(0)
        f.truncate()
        f.write(what)
        f.flush()
        yield f


def watch(command, what):
    """Run one command to its end inside the limits. Returns its exit code."""
    def stop(number, _):
        raise SystemExit(128 + number)
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, stop)
    with turn(what) as lock:
        # The job holds the lock too: if only this watcher is killed, others still wait.
        job = subprocess.Popen(command, env=os.environ | {INSIDE: what}, start_new_session=True,
                               pass_fds=[lock.fileno()])
        seen, most = {}, limit()
        try:
            while True:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    return job.wait(1)
                seen = now = family(job.pid, seen)
                used = sum(footprint(p) for p in now)
                films = sum(name == "ffmpeg" for name in now.values())
                if used > most or films > MAX_FFMPEG:
                    print(f"\nSTOPPED {what} to keep the computer usable: it had {films} FFmpeg "
                          f"open and used {used / GB:.1f} GB. The limits are {MAX_FFMPEG} FFmpeg "
                          f"and {most / GB:.1f} GB. Close each FFmpeg before the next one opens "
                          "(jobs.reader), or work in smaller parts.", file=sys.stderr, flush=True)
                    return 3
        finally:
            close(job.pid, seen)
            job.wait()


def run(main):
    """Start a tool's main() as a watched job. Only asking for help needs no turn."""
    if os.environ.get(INSIDE) or {"-h", "--help"} & set(sys.argv[1:]):
        return main()
    with contextlib.suppress(OSError):
        os.nice(max(0, 15 - os.nice(0)))  # other programs go first
    sys.exit(watch([sys.executable, *sys.orig_argv[1:]], Path(sys.argv[0]).stem))


@contextlib.contextmanager
def reader(command, **options):
    """An FFmpeg that writes to a pipe. It is gone when the block ends, also after an error.

    Leaving a Popen to Python is not enough: Python keeps one that still runs, with its pipe open,
    so an FFmpeg with more to write waits forever and keeps its memory.
    """
    p = subprocess.Popen(command, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, **options)
    try:
        yield p.stdout
    finally:
        if p.poll() is None:
            p.kill()  # it only had more to give, nothing is lost
        p.stdout.close()
        p.wait()


def join(pieces, size, command, **options):
    """Feed pieces of raw video, one after another, to one FFmpeg that reads them from its input.

    pieces: (command that writes raw frames, number of frames). Only one is open at a time, so
    memory does not grow with their number. size: bytes in a frame.
    """
    final = subprocess.Popen(command, stdin=subprocess.PIPE, **options)
    try:
        for n, (piece, frames) in enumerate(pieces, 1):
            frame = None
            with reader(piece, **options) as film:
                for _ in range(frames):
                    data = film.read(size)
                    if len(data) == size:
                        frame = data
                    elif frame is None:
                        sys.exit(f"piece {n}: FFmpeg gave no picture")
                    final.stdin.write(frame)  # one that ends early holds its last picture
        final.stdin.close()
        if final.wait():
            sys.exit("FFmpeg could not finish the video")
    except BrokenPipeError:
        sys.exit("FFmpeg stopped before the video was finished")
    finally:
        if final.poll() is None:
            final.kill()
            final.wait()


def main():
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        sys.exit(__doc__)
    script = Path(sys.argv[1])
    if not script.is_file():
        sys.exit(f"No such file: {script}")
    if os.environ.get(INSIDE):
        sys.exit(subprocess.run([sys.executable, *sys.argv[1:]]).returncode)
    os.environ["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(Path(__file__).resolve().parent), os.environ.get("PYTHONPATH")]))
    with contextlib.suppress(OSError):
        os.nice(max(0, 15 - os.nice(0)))
    sys.exit(watch([sys.executable, *sys.argv[1:]], script.stem))


if __name__ == "__main__":
    main()
