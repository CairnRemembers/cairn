"""Seekable plain sources and bounded streaming reads of relocated archives."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import time
from .codex_native import require, MAX_BATCH


def locate(saved, thread, roots, deadline):
    from .capture_fence import canonical, normalize_windows_path
    saved = Path(normalize_windows_path(saved))
    require(saved.name.endswith(("-"+thread+".jsonl", "-"+thread+".jsonl.zst")), "source_name_mismatch")
    if saved.is_file():
        return canonical(saved)
    directories = {saved.parent}
    date = re.match(r"rollout-(\d{4})-(\d{2})-(\d{2})T", saved.name)
    for root in roots:
        if root.name == "archived_sessions":
            directories.add(root)
        elif date:
            directories.add(root.joinpath(*date.groups()))
    candidates = set()
    for directory in directories:
        require(time.monotonic() < deadline, "time_budget")
        for path in directory.glob("*-"+thread+".jsonl*"):
            if path.name.endswith(("-"+thread+".jsonl", "-"+thread+".jsonl.zst")):
                candidates.add(canonical(path))
    require(len(candidates) == 1, "no_unique_source")
    return candidates.pop()


class CompressedStream:
    """One forward decompression; seeks only address retained, verified bytes.

    Keep header and enrollment anchor plus one batch behind the frontier for
    completed-turn reconciliation and one batch ahead for new capture. A first
    frame's content size alone cannot prove a concatenated archive is drained.
    """
    def __init__(self, path, deadline, frontier, enrollment_offset=0):
        from compression import zstd
        from .codex_native import MAX_LINE
        self.path, self.deadline = path, deadline
        stat = path.stat()
        self.signature = (stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns)
        self.position = 0
        self.at_eof = False
        self.parts = []
        limit = frontier + MAX_BATCH + 1
        # Include one prior batch for replay/reconciliation, not just its anchor.
        ranges = [(max(0,enrollment_offset-4096),enrollment_offset),
                  (max(0,frontier-MAX_BATCH-4096),limit)]
        ranges.sort()
        merged = []
        for begin,end in ranges:
            if end <= begin:
                continue
            if merged and begin <= merged[-1][1]:
                merged[-1] = (merged[-1][0],max(end,merged[-1][1]))
            else:
                merged.append((begin,end))
        buffers = [bytearray() for _ in merged]
        # Context management closes even on constructor timeout/decompression errors.
        with zstd.open(path,"rb") as raw:
            self._time()
            header = raw.readline(MAX_LINE+1)
            self._time()
            require(len(header)<=MAX_LINE and header.endswith(b"\n"),"incomplete_or_large_row")
            offset = 0
            chunk = header
            while chunk:
                end = offset + len(chunk)
                for index,(low,high) in enumerate(merged):
                    a,b = max(offset,low),min(end,high)
                    if a < b:
                        buffers[index].extend(chunk[a-offset:b-offset])
                offset = end
                if offset >= limit:
                    break
                self._time()
                chunk = raw.read(min(65536,limit-offset))
                self._time()
                if not chunk:
                    self.at_eof = True
            self.logical_size = offset
        self.parts = [(0,header)] + [(low,bytes(buf)) for (low,_),buf in zip(merged,buffers) if buf]
        self.verify()

    def _time(self):
        require(time.monotonic() < self.deadline,"time_budget")

    def verify(self):
        stat = self.path.stat()
        require((stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns) == self.signature,
                "source_changed_during_read")

    def tell(self):
        return self.position

    def read(self, count):
        self._time()
        require(0 <= count <= MAX_BATCH,"read_budget")
        end = min(self.logical_size,self.position+count)
        result = bytearray()
        while self.position < end:
            available = [(low,data) for low,data in self.parts if low <= self.position < low+len(data)]
            require(available,"compressed_seek_outside_window")
            low,data = max(available,key=lambda part:part[0]+len(part[1]))
            stop = min(end,low+len(data))
            result.extend(data[self.position-low:stop-low])
            self.position = stop
        self._time()
        return bytes(result)

    def readline(self, count):
        self._time()
        require(0 <= count <= MAX_BATCH,"read_budget")
        if self.position >= self.logical_size or not count:
            return b""
        available = [(low,data) for low,data in self.parts if low <= self.position < low+len(data)]
        require(available,"compressed_seek_outside_window")
        low,data = max(available,key=lambda part:part[0]+len(part[1]))
        start = self.position-low
        stop = min(len(data),start+count)
        newline = data.find(b"\n",start,stop)
        if newline >= 0:
            stop = newline+1
        result = data[start:stop]
        self.position += len(result)
        return result

    def seek(self, offset):
        self._time()
        require(0 <= offset <= self.logical_size,"frontier_truncated")
        require(offset == self.logical_size or any(low <= offset < low+len(data) for low,data in self.parts),
                "compressed_seek_outside_window")
        self.position = offset
        return offset

    def close(self):
        self.parts = []


@contextmanager
def open_source(path, deadline, frontier=0, enrollment_offset=0):
    if path.suffix != ".zst":
        with path.open("rb") as stream:
            yield stream
        return
    stream = CompressedStream(path,deadline,frontier,enrollment_offset)
    try:
        stream.verify()
        yield stream
    finally:
        stream.close()


def size(stream):
    return stream.logical_size if isinstance(stream, CompressedStream) else os.fstat(stream.fileno()).st_size
