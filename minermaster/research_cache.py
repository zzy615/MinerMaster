"""Reusable bounded batch stream for repeated local CSV research."""
import os
from pathlib import Path
import struct

import pyarrow as pa

from .batch_io import arrow_frames
from .ingestion import read_batches
from .local_data import verify_source
from .resources import MIB
from .store import uid


CACHE_BYTES = 2048 * MIB
MAX_BLOCK = 32 * MIB


def research_batches(store, record, meter, columns, start, end, symbols, *, purpose=None):
    args = (store, record, meter, columns, start, end, symbols)
    sources = record.get("source_files", ())
    if record.get("storage_mode") != "external" or not sources or any(
        item["format"] != "csv" or item["integrity"] != "size_mtime" for item in sources
    ):
        yield from read_batches(*args)
        return

    relocated = {item["original_path"]: item["replacement"] for item in store.list("source_relocation")
                 if item["dataset_id"] == record["id"]}
    source_list = [relocated.get(item["path"], {k: v for k, v in item.items() if k != "verified_partition_date"})
                   for item in sources]
    key = store.cache_key(["research-input-v1", record["id"], record["version"], record["mapping"],
                           record["scope"], source_list, columns, start, end, sorted(symbols) if symbols else None,
                           *([purpose] if purpose is not None else [])])
    cache = store.path(f"cache/research-input-{key}.arrow")
    if cache.is_file():
        for source in source_list:
            meter.check()
            verify_source(source, meter)
        meter.input_cache_hit = True
        yield from read_stream(cache, meter)
        for source in source_list:
            meter.check()
            verify_source(source, meter)
        return

    room = min(meter.budget.output_bytes, CACHE_BYTES - sum(item.stat().st_size
               for item in cache.parent.glob("research-input-*.arrow") if item.is_file()))
    temp = cache.with_suffix(f".{uid()}.tmp")
    writer = None
    try:
        if room > 0:
            try:
                writer = temp.open("xb")
            except OSError:
                pass
        for frame in read_batches(*args):
            if writer:
                try:
                    meter.check(int(frame.memory_usage(deep=True).sum()) * 2)
                    table = pa.Table.from_pandas(frame, preserve_index=False)
                    buffer = pa.BufferOutputStream()
                    with pa.ipc.new_stream(buffer, table.schema) as stream:
                        stream.write_table(table)
                    data = buffer.getvalue()
                    if len(data) > MAX_BLOCK or len(data) + 4 > room:
                        writer.close()
                        writer = None
                    else:
                        writer.write(struct.pack("<I", len(data)))
                        writer.write(data)
                        room -= len(data) + 4
                except (OSError, pa.ArrowException):
                    writer.close()
                    writer = None
            yield frame
        if writer:
            writer.close()
            try:
                os.replace(temp, cache)
            except OSError:
                pass
    finally:
        if writer and not writer.closed:
            writer.close()
        temp.unlink(missing_ok=True)


def read_stream(path: Path, meter):
    with path.open("rb") as stream:
        while prefix := stream.read(4):
            if len(prefix) != 4:
                raise ValueError("研究输入缓存不完整，请清除缓存后重试")
            size, = struct.unpack("<I", prefix)
            if not 0 < size <= MAX_BLOCK:
                raise ValueError("研究输入缓存块无效，请清除缓存后重试")
            meter.check(size * 4)
            meter.scan(size + 4)
            data = stream.read(size)
            if len(data) != size:
                raise ValueError("研究输入缓存不完整，请清除缓存后重试")
            meter.source_bytes += size + 4
            with pa.ipc.open_stream(data) as reader:
                for batch in reader:
                    yield from arrow_frames(batch, meter)
