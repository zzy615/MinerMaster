"""Single-use, training-only, bounded Arrow long-table handoff."""
import hashlib
import os
import struct
import time

import pyarrow as pa

from .ingestion import effective_source
from .local_data import verify_source
from .research_cache import CACHE_BYTES, MAX_BLOCK, read_stream
from .store import uid


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def handoff(store, record, meter, columns, start, end, symbols, *, spec, price,
            consume, context, daily_reader=None):
    from .l1_input import batches
    args = store, record, meter, columns, start, end, symbols
    if daily_reader:
        sources = []
        zone = record["partition_timezone"]
        lo = start.tz_convert(zone).date().isoformat() if start is not None else ""
        hi = end.tz_convert(zone).date().isoformat()
        signature = []
        for item in record["shards"]:
            if lo <= item["path"][5:15] <= hi:
                stat = store.path(record["path"] + "/" + item["path"]).stat()
                signature.append((item["path"], stat.st_size, stat.st_mtime_ns))
        context = ["daily-training-v1", context, signature]
    else:
        sources = [effective_source(store, record["id"], src) for src in record["source_files"]]
    def input_stream():
        return daily_reader(*args) if daily_reader else batches(*args, spec=spec, price=price)
    key = store.cache_key(["l1-training-v1", record["id"], record["version"], record["mapping"],
                           record.get("scope"), sources, columns, start, end, sorted(symbols or []),
                           context, spec, price])
    folder = store.path("cache")
    room = CACHE_BYTES
    import re
    for path in folder.glob("l1-*"):
        if not re.fullmatch(r"l1-[0-9a-f]{64}-(?:[0-9a-f]{32}\.tmp|[0-9a-f]{64}\.arrow)", path.name):
            continue
        try:
            stat = path.stat()
            if time.time() - stat.st_mtime > 3600 and path.suffix in (".arrow", ".tmp"):
                path.unlink()
            else:
                room -= stat.st_size
        except OSError:
            continue

    temp = folder / f"l1-{key}-{uid()}.tmp"
    if consume:
        for ready in folder.glob(f"l1-{key}-*.arrow"):
            try:
                ready.rename(temp)
            except OSError:
                continue
            try:
                for source in sources:
                    verify_source(source, meter)
                if digest(temp) != ready.stem.split("-")[-1]:
                    continue
                meter.input_cache_hit = True
                yield from read_stream(temp, meter)
                return
            finally:
                temp.unlink(missing_ok=True)
        yield from input_stream()
        return

    if meter.budget.output_bytes is not None:
        room = min(room, meter.budget.output_bytes - meter.written)
    writer = None
    try:
        if room > 0:
            try:
                writer = temp.open("xb")
            except OSError:
                pass
        for frame in input_stream():
            if writer:
                try:
                    table = pa.Table.from_pandas(frame, preserve_index=False)
                    for chunk in table.to_batches(max_chunksize=meter.budget.batch_rows):
                        meter.check(chunk.nbytes * 3)
                        buf = pa.BufferOutputStream()
                        with pa.ipc.new_stream(buf, chunk.schema) as stream:
                            stream.write_batch(chunk)
                        data = buf.getvalue()
                        room -= len(data) + 4
                        if room < 0 or len(data) > MAX_BLOCK:
                            raise OSError("L1 handoff exceeds temporary space")
                        writer.write(struct.pack("<I", len(data)))
                        writer.write(data)
                        meter.output(len(data) + 4)
                except (OSError, pa.ArrowException):
                    writer.close()
                    writer = None
            yield frame
        if writer:
            try:
                writer.close()
                if temp.stat().st_size:
                    os.replace(temp, folder / f"l1-{key}-{digest(temp)}.arrow")
            except OSError:
                pass
    finally:
        if writer and not writer.closed:
            writer.close()
        temp.unlink(missing_ok=True)
