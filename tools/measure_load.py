"""What DotVoice costs this PC: every process it runs (the interface and its WebView2 processes, the
administrator agent, the core), read from the kernel's own process snapshot - a few milliseconds, no
handle, elevated processes included.

    .venv\\Scripts\\python.exe tools\\measure_load.py [SECONDS] [--label idle] [--json out.json] [--pid N ...]

wake/s: context switches per second (each one ends a rest of the CPU); cpu: % of one core, from the
cycles the processor counted (not from the kernel's CPU times: those charge whole clock ticks to whoever
runs at the tick, and work in step with the sound comes out as anything from half to four times what it
is); MB: working set and private memory; vram: dedicated graphics memory (the performance counter Task
Manager shows). audiodg is Windows' audio engine: it works for DotVoice's streams and everyone else's.
--pid measures those processes instead (e.g. a test run)."""
import argparse
import ctypes as c
from ctypes import wintypes as w
import json
import re
import struct
import time

ntdll, kernel32 = c.WinDLL('ntdll'), c.WinDLL('kernel32', use_last_error=True)
kernel32.OpenProcess.restype = kernel32.GetCurrentThread.restype = c.c_void_p
kernel32.QueryThreadCycleTime.argtypes = [c.c_void_p, c.POINTER(c.c_ulonglong)]
SYSTEM_PROCESS_INFORMATION, TOO_SMALL = 5, 0xC0000004
HEAD, THREAD = 0x100, 0x50   # sizes of SYSTEM_PROCESS_INFORMATION and SYSTEM_THREAD_INFORMATION (x64)


def snapshot():
    """{pid: {...}} for every process now."""
    size = 1 << 20
    while True:
        buffer, needed = c.create_string_buffer(size), w.ULONG()
        status = ntdll.NtQuerySystemInformation(SYSTEM_PROCESS_INFORMATION, buffer, size, c.byref(needed)) & 0xFFFFFFFF
        if status != TOO_SMALL:
            break
        size = needed.value + (1 << 16)
    if status:
        raise OSError(f'NtQuerySystemInformation: 0x{status:08x}')
    raw, at, found = buffer.raw, 0, {}
    base = c.addressof(buffer)
    while True:
        following, threads = struct.unpack_from('<II', raw, at)
        length, _, text = struct.unpack_from('<HHxxxxQ', raw, at + 0x38)
        pid, parent = struct.unpack_from('<QQ', raw, at + 0x50)
        name = raw[text - base:text - base + length].decode('utf-16-le') if text else ''
        switches = {struct.unpack_from('<Q', raw, at + HEAD + i * THREAD + 0x30)[0]:   # by thread
                    struct.unpack_from('<I', raw, at + HEAD + i * THREAD + 0x40)[0] for i in range(threads)}
        found[pid] = {'name': name, 'parent': parent, 'threads': threads,
                      'cycles': struct.unpack_from('<Q', raw, at + 0x18)[0],
                      'handles': struct.unpack_from('<I', raw, at + 0x60)[0],
                      'ws': struct.unpack_from('<Q', raw, at + 0x90)[0],
                      'private': struct.unpack_from('<Q', raw, at + 0xC8)[0], 'switches': switches}
        if not following:
            return found
        at += following


def thread_cycles():
    """The cycles this thread has run so far."""
    value = c.c_ulonglong()
    if not kernel32.QueryThreadCycleTime(kernel32.GetCurrentThread(), c.byref(value)):
        raise c.WinError(c.get_last_error())
    return value.value


def cycle_rate():
    """Cycles in a second of running (a constant of the processor): the best of a few short sprints."""
    best = 0
    for _ in range(5):
        began, cycles, elapsed = time.perf_counter(), thread_cycles(), 0
        while elapsed < .03:
            elapsed = time.perf_counter() - began
        best = max(best, (thread_cycles() - cycles) / elapsed)
    return best


def switched(before, after):
    """Context switches between two snapshots of a process, thread by thread: one that ended in between
    took its whole count along (a sum over the process fell, and came out as 200 million a second)."""
    return sum((count - before.get(thread, 0)) % 2**32 for thread, count in after.items())


def video_memory():
    """{pid: bytes} of dedicated graphics memory; empty where Windows has no such counter."""
    pdh, found = c.WinDLL('pdh'), {}
    query, counter = c.c_void_p(), c.c_void_p()
    if pdh.PdhOpenQueryW(None, None, c.byref(query)):
        return found
    try:
        if (pdh.PdhAddEnglishCounterW(query, r'\GPU Process Memory(*)\Dedicated Usage', None, c.byref(counter))
                or pdh.PdhCollectQueryData(query)):
            return found
        size, count = w.DWORD(0), w.DWORD(0)
        LARGE = 0x400
        pdh.PdhGetFormattedCounterArrayW(counter, LARGE, c.byref(size), c.byref(count), None)
        buffer = c.create_string_buffer(size.value + 64)
        if pdh.PdhGetFormattedCounterArrayW(counter, LARGE, c.byref(size), c.byref(count), buffer):
            return found
        for i in range(count.value):
            name, status, value = struct.unpack_from('<QIxxxxq', buffer.raw, i * 24)
            pid = re.match(r'pid_(\d+)_', c.wstring_at(name))
            if pid and status in (0, 1):
                found[int(pid.group(1))] = found.get(int(pid.group(1)), 0) + value
        return found
    finally:
        pdh.PdhCloseQuery(query)


def command_line(pid):
    handle = kernel32.OpenProcess(0x1000, False, pid)   # limited information: not of an elevated process
    if not handle:
        return ''
    try:
        buffer, needed = c.create_string_buffer(64 << 10), w.ULONG()
        if ntdll.NtQueryInformationProcess(c.c_void_p(handle), 60, buffer, len(buffer), c.byref(needed)):
            return ''
        length, _, text = struct.unpack_from('<HHxxxxQ', buffer.raw, 0)
        return c.wstring_at(text, length // 2)
    finally:
        kernel32.CloseHandle(c.c_void_p(handle))


def dotvoice(processes):
    """DotVoice's processes and the WebView2 processes below its interface, each with its part."""
    mine = {pid for pid, p in processes.items() if p['name'] in ('DotVoice.exe', 'dotvoice-core.exe')}
    while True:
        more = {pid for pid, p in processes.items()
                if pid not in mine and p['parent'] in mine and p['name'] == 'msedgewebview2.exe'}
        if not more:
            break
        mine |= more
    parts = {}
    for pid in mine:
        line, name = command_line(pid), processes[pid]['name']
        if name == 'dotvoice-core.exe':
            parts[pid] = 'core'
        elif name == 'DotVoice.exe':
            parts[pid] = 'interface' if line and '--elevated-task' not in line else 'agent'
        else:
            kind = re.search(r'--type=([a-z-]+)', line)
            service = re.search(r'--utility-sub-type=[\w.]*?(\w+)(?=\s|"|$)', line)
            parts[pid] = 'web ' + (service.group(1) if service else kind.group(1) if kind else 'browser')
    return parts


def measure(seconds, pids=None):
    """(rows, their total, audiodg's row or None)."""
    rate, before = cycle_rate(), snapshot()
    parts = {pid: before[pid]['name'] for pid in pids} if pids else dotvoice(before)
    engine = next((pid for pid, p in before.items() if p['name'].lower() == 'audiodg.exe' and pid not in parts), None)
    if engine:
        parts[engine] = 'audiodg'
    began = time.perf_counter()
    time.sleep(seconds)
    after, elapsed = snapshot(), time.perf_counter() - began
    video = video_memory()
    rows = []
    for pid, part in parts.items():
        a, b = before.get(pid), after.get(pid)
        if a and b:
            rows.append({'part': part, 'pid': pid, 'wake/s': round(switched(a['switches'], b['switches']) / elapsed, 1),
                         'cpu': round((b['cycles'] - a['cycles']) / rate / elapsed * 100, 2), 'ws_mb': round(b['ws'] / 2**20, 1),
                         'private_mb': round(b['private'] / 2**20, 1), 'vram_mb': round(video.get(pid, 0) / 2**20, 1),
                         'handles': b['handles'], 'threads': b['threads']})
    audio = next((row for row in rows if row['pid'] == engine), None)
    rows = sorted((row for row in rows if row is not audio), key=lambda row: (-row['wake/s'], row['part']))
    keys = ('wake/s', 'cpu', 'ws_mb', 'private_mb', 'vram_mb', 'handles', 'threads')
    return rows, {'part': 'TOTAL', 'pid': len(rows), **{key: round(sum(row[key] for row in rows), 2) for key in keys}}, audio


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('seconds', nargs='?', type=float, default=20)
    parser.add_argument('--label', default='')
    parser.add_argument('--json')
    parser.add_argument('--pid', type=int, nargs='+')
    args = parser.parse_args()
    rows, total, audio = measure(args.seconds, args.pid)
    print(f'{args.label or "DotVoice"}: {args.seconds:.0f} s at {time.strftime("%H:%M:%S")}')
    print(f'{"part":22}{"pid":>7}{"wake/s":>9}{"cpu %":>8}{"ws MB":>8}{"priv MB":>9}{"vram MB":>9}{"handles":>9}{"threads":>9}')
    for row in rows + [total] + ([audio] if audio else []):
        print(f'{row["part"]:22}{row["pid"]:>7}{row["wake/s"]:>9}{row["cpu"]:>8}{row["ws_mb"]:>8}{row["private_mb"]:>9}{row["vram_mb"]:>9}'
              f'{row["handles"]:>9}{row["threads"]:>9}')
    if args.json:
        with open(args.json, 'w', encoding='utf-8') as file:
            json.dump({'label': args.label, 'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'seconds': args.seconds,
                       'rows': rows, 'total': total, 'audiodg': audio}, file, ensure_ascii=False, indent=1)


if __name__ == '__main__':
    main()
