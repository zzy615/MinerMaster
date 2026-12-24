"""Bounded readers for tabular source files."""
import csv
import gzip
import io
from pathlib import Path
import struct
from contextlib import contextmanager

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .local_data import file_format
from .resources import BudgetExceeded


class CsvLines:
    def __init__(self, stream, meter):
        self.stream, self.meter = stream, meter
        self.remaining = meter.budget.record_bytes

    def __iter__(self):
        return self

    def __next__(self):
        data = self.stream.readline(self.remaining + 1)
        if not data:
            raise StopIteration
        self.meter.scan(len(data))
        self.remaining -= len(data)
        if self.remaining < 0:
            raise BudgetExceeded("CSV 单条记录超过字节预算")
        return data.decode("utf-8")

    def records(self):
        reader = csv.reader(self, strict=True)
        count = 0
        while True:
            if count % 128 == 0:
                self.meter.check(self.meter.budget.parse_bytes)
            self.remaining = self.meter.budget.record_bytes
            record = next(reader, None)
            if record is None:
                return
            count += 1
            if record:
                yield record


@contextmanager
def csv_stream(path, meter):
    with path.open("rb") as raw:
        try:
            if file_format(path) == "csv.gz":
                with gzip.GzipFile(fileobj=raw) as decoded:
                    yield decoded
            else:
                yield raw
        finally:
            meter.source_bytes += raw.tell()


def csv_batches(path, meter, columns=None, strings=()):
    with csv_stream(path, meter) as stream:
        records = CsvLines(stream, meter).records()
        header = next(records, None)
        if header is None:
            raise ValueError("CSV 缺少表头")
        header[0] = header[0].removeprefix("\ufeff")
        if len(set(header)) != len(header):
            raise ValueError("CSV 字段名重复")
        selected = list(columns or header)
        offsets = [header.index(name) for name in selected]
        data, size = [], 0
        budget = meter.budget
        for row in records:
            if len(row) != len(header):
                raise ValueError("CSV 字段数与表头不一致")
            projected = [row[index] for index in offsets]
            row_size = 128 + sum(64 + 4 * len(value) for value in projected)
            if row_size > budget.batch_bytes:
                raise BudgetExceeded("CSV 单行超出批次预算")
            if data and (len(data) >= budget.batch_rows or size + row_size > budget.batch_bytes):
                yield csv_frame(data, selected, strings, meter, size)
                data, size = [], 0
            data.append(projected)
            size += row_size
        if data:
            yield csv_frame(data, selected, strings, meter, size)


def csv_frame(rows, columns, strings, meter, size):
    meter.check(3 * size)
    frame = pd.DataFrame.from_records(rows, columns=columns)
    for name in columns:
        values = frame[name].replace("", None)
        if name not in strings:
            numeric = pd.to_numeric(values, errors="coerce")
            if not (values.notna() & numeric.isna()).any():
                values = numeric
        frame[name] = values
    return frame


def open_parquet(path, meter):
    budget = meter.budget
    with path.open("rb") as stream:
        stream.seek(-8, io.SEEK_END)
        length, magic = struct.unpack("<I4s", stream.read(8))
    if magic != b"PAR1" or length > budget.batch_bytes:
        raise BudgetExceeded("Parquet 元数据无法在预算内读取")
    meter.check(length * 4)
    meter.source_bytes += length + 8
    return pq.ParquetFile(path, pre_buffer=False, thrift_string_size_limit=budget.batch_bytes,
                          thrift_container_size_limit=budget.batch_bytes)


def source_columns(path, meter):
    path = Path(path)
    fmt = file_format(path)
    if fmt.startswith("csv"):
        with csv_stream(path, meter) as stream:
            header = next(CsvLines(stream, meter).records(), None)
        if not header:
            raise ValueError("CSV 缺少表头")
        header[0] = header[0].removeprefix("\ufeff")
        return header
    if fmt == "parquet":
        file = open_parquet(path, meter)
        try:
            return file.schema_arrow.names
        finally:
            file.close()
    with path.open("rb") as stream, pa.memory_map(str(path), "r") as mapped:
        # Inspect bounded footer metadata before opening the IPC reader.
        stream.seek(-10, io.SEEK_END)
        length, magic = struct.unpack("<I6s", stream.read(10))
        if magic != b"ARROW1" or length > meter.budget.batch_bytes:
            raise BudgetExceeded("需要具有可定界元数据的 Feather V2")
        meter.check(length * 4)
        meter.source_bytes += length + 10
        return pa.ipc.open_file(mapped).schema.names


def parquet_batches(path, meter, columns=None, accept_group=None, select_rows=None):
    budget = meter.budget
    file = open_parquet(path, meter)
    try:
        for index in range(file.num_row_groups):
            group = file.metadata.row_group(index)
            if accept_group and not accept_group(group):
                continue
            chunks = [group.column(i) for i in range(group.num_columns)]
            chosen = set(columns or file.schema_arrow.names)
            selected = [chunk for chunk in chunks if chunk.path_in_schema.split(".")[0] in chosen]
            sizes = [chunk.total_uncompressed_size for chunk in selected]
            if any(size < 0 for size in sizes):
                raise BudgetExceeded("Parquet 列块未提供有效解码上界")
            decoded = sum(sizes)
            meter.check(decoded * 3 + budget.batch_bytes)
            meter.scan(decoded)
            meter.source_bytes += sum(chunk.total_compressed_size for chunk in selected)
            for batch in file.iter_batches(batch_size=budget.batch_rows, row_groups=[index],
                                           columns=columns, use_threads=False):
                if select_rows is not None:
                    batch = select_rows(batch)
                    if not batch.num_rows:
                        continue
                yield from arrow_frames(batch, meter)
    finally:
        file.close()


def arrow_frames(batch, meter):
    if batch.nbytes > meter.budget.batch_bytes:
        if batch.num_rows <= 1:
            raise BudgetExceeded("单行超出解码批次预算")
        half = batch.num_rows // 2
        yield from arrow_frames(batch.slice(0, half), meter)
        yield from arrow_frames(batch.slice(half), meter)
    else:
        meter.check(batch.nbytes * 5)
        if any(pa.types.is_time64(field.type) for field in batch.schema):
            # datetime.time only represents microseconds. Preserve all nine
            # decimal places when passing Arrow time64 through pandas.
            columns = [column.cast(pa.string()) if pa.types.is_time64(column.type) else column
                       for column in batch.columns]
            batch = pa.RecordBatch.from_arrays(columns, names=batch.schema.names)
        yield batch.to_pandas(use_threads=False)


def field(data, table, index):
    vtable = table - struct.unpack_from("<i", data, table)[0]
    length = struct.unpack_from("<H", data, vtable)[0]
    position = 4 + 2 * index
    if position >= length:
        return None
    offset = struct.unpack_from("<H", data, vtable + position)[0]
    return table + offset if offset else None


def pointer(data, position):
    return position + struct.unpack_from("<I", data, position)[0]


def feather_blocks(stream, meter):
    """Inspect Arrow IPC footer and each buffer's decoded-length prefix before decoding."""
    budget = meter.budget
    size = stream.seek(0, io.SEEK_END)
    stream.seek(-10, io.SEEK_END)
    length, magic = struct.unpack("<I6s", stream.read(10))
    if magic != b"ARROW1" or length > min(budget.batch_bytes, size - 10):
        raise ValueError("需要具有可定界元数据的 Feather V2")
    stream.seek(size - 10 - length)
    footer = stream.read(length)
    with meter.lock:
        meter.source_bytes += length + 10
    blocks = field(footer, pointer(footer, 0), 3)
    dictionaries = field(footer, pointer(footer, 0), 2)
    if dictionaries is not None and struct.unpack_from("<I", footer, pointer(footer, dictionaries))[0]:
        raise BudgetExceeded("Feather 字典批次目前无法安全定界，请先转换为非字典分片")
    if blocks is None:
        return
    start = pointer(footer, blocks)
    count = struct.unpack_from("<I", footer, start)[0]
    for index in range(count):
        offset, meta_size, body_size = struct.unpack_from("<qi4xq", footer, start + 4 + 24 * index)
        if offset < 0 or not 0 < meta_size <= budget.batch_bytes or body_size < 0 or offset + meta_size + body_size > size:
            raise BudgetExceeded("Feather 批次位置或元数据大小无效")
        stream.seek(offset)
        meta = stream.read(meta_size)
        with meter.lock:
            meter.source_bytes += meta_size
        prefix = 8 if meta[:4] == b"\xff" * 4 else 4
        header = pointer(meta, field(meta, pointer(meta, prefix), 2))
        vector = pointer(meta, field(meta, header, 2))
        compressed = field(meta, header, 3) is not None
        decoded = 0
        for entry in range(struct.unpack_from("<I", meta, vector)[0]):
            location, size_on_disk = struct.unpack_from("<qq", meta, vector + 4 + 16 * entry)
            if location < 0 or size_on_disk < 0 or location + size_on_disk > body_size:
                raise BudgetExceeded("Feather 缓冲区大小无效")
            if compressed and size_on_disk:
                if size_on_disk < 8:
                    raise BudgetExceeded("Feather 压缩缓冲区无效")
                stream.seek(offset + meta_size + location)
                expanded = struct.unpack("<q", stream.read(8))[0]
                if expanded < -1:
                    raise BudgetExceeded("Feather 解压长度无效")
                decoded += expanded if expanded >= 0 else size_on_disk - 8
            else:
                decoded += size_on_disk
        if decoded > budget.shard_decoded_bytes:
            raise BudgetExceeded("Feather 批次解码上界超过预算")
        yield index, decoded, body_size


def feather_batches(path, meter, columns=None):
    with path.open("rb") as stream, pa.memory_map(str(path), "r") as mapped:
        indexes = feather_blocks(stream, meter)
        first = next(indexes, None)
        if first is None:
            return
        schema = pa.ipc.open_file(mapped).schema
        selected = [schema.get_field_index(name) for name in columns] if columns else None
        if selected is not None and -1 in selected:
            raise ValueError("Feather 缺少指定字段")
        options = pa.ipc.IpcReadOptions(use_threads=False, included_fields=selected)
        reader = pa.ipc.open_file(mapped, options=options)
        from itertools import chain
        for index, decoded, stored in chain((first,), indexes):
            meter.check(decoded * 2 + stored + meter.budget.batch_bytes)
            meter.scan(decoded)
            with meter.lock:
                meter.source_bytes += stored
            batch = reader.get_batch(index)
            for offset in range(0, batch.num_rows, meter.budget.batch_rows):
                yield from arrow_frames(batch.slice(offset, meter.budget.batch_rows), meter)


def batches(path, meter, columns=None, strings=(), accept_group=None, select_rows=None):
    path = Path(path)
    fmt = file_format(path)
    if fmt.startswith("csv"):
        return csv_batches(path, meter, columns, strings)
    if fmt == "parquet":
        return parquet_batches(path, meter, columns, accept_group, select_rows)
    return feather_batches(path, meter, columns)
