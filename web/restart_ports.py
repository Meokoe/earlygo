import json
import msvcrt
import os
import signal
import subprocess
from pathlib import Path
from time import monotonic, sleep


ROOT = Path(__file__).resolve().parents[1]
PORTS = {8000, 8501}


def listeners():
    snapshot = subprocess.run(("netstat.exe", "-ano"), capture_output=True, check=True, timeout=8)
    active = {}
    for line in snapshot.stdout.decode("ascii", errors="replace").splitlines():
        fields = line.split()
        if len(fields) != 5 or fields[0] != "TCP" or fields[2] not in {"0.0.0.0:0", "[::]:0"}:
            continue
        # Windows reports an unspecified peer on listening sockets, across system languages.
        port = int(fields[1].rsplit(":", 1)[1])
        if port in PORTS:
            active.setdefault(int(fields[-1]), set()).add(port)
    return active


def format_ports(ports):
    return ", ".join(str(port) for port in sorted(ports))


def release_ports(messages):
    deadline = monotonic() + 12
    stopping = set()
    while active := listeners():
        if monotonic() >= deadline:
            raise RuntimeError(messages["ports_still_in_use"].format(format_ports(set().union(*active.values()))))
        for pid in active.keys() - stopping:
            # The other listener may have exited while stopping its peer.
            ports = listeners().get(pid)
            if not ports:
                continue
            print(messages["stopping_ports"].format(format_ports(ports), pid), flush=True)
            try:
                if pid <= 4:
                    raise PermissionError("Windows 系统进程。")
                os.kill(pid, signal.SIGTERM)
            except OSError as error:
                if pid in listeners():
                    raise RuntimeError(messages["port_stop_failed"].format(format_ports(ports), pid, error)) from None
            stopping.add(pid)
        sleep(0.25)


def restart():
    messages = json.loads(Path(__file__).with_name("start-messages.json").read_text(encoding="utf-8"))
    lock_path = ROOT / ".reverse-trip" / "windows-start.lock"
    try:
        lock_path.parent.mkdir(exist_ok=True)
        with lock_path.open("a+b") as lock:
            # Keep the lock through both health checks so overlapping clicks restart in order.
            deadline = monotonic() + 100
            while True:
                lock.seek(0)
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if monotonic() >= deadline:
                        raise RuntimeError(messages["startup_busy"]) from None
                    sleep(0.25)
            print(messages["check_ports"], flush=True)
            release_ports(messages)
            return subprocess.call((os.environ["ComSpec"], "/d", "/c", "call", "start.bat", "--launch-services"),
                                   cwd=ROOT)
    except RuntimeError as error:
        print(error, flush=True)
    except (OSError, subprocess.SubprocessError) as error:
        print(messages["startup_check_failed"].format(error), flush=True)
    return 1


if __name__ == "__main__":
    raise SystemExit(restart())
