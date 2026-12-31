"""证据上传读取安全回归：20 MiB 上限、固定分块和提前拒绝。"""

from __future__ import annotations

import asyncio

import pytest

from senta.api.routers.evidence import (
    MAX_EVIDENCE_BYTES,
    _READ_CHUNK_BYTES,
    _read_upload_limited,
)
from senta.core.errors import ValidationError


class _Request:
    def __init__(self, headers: dict[str, str] | None = None) -> None:
        self.headers = headers or {}


class _ChunkedUpload:
    """仅提供 UploadFile.read 所需接口，并记录服务端请求的块大小。"""

    def __init__(self, raw: bytes) -> None:
        self._raw = raw
        self._offset = 0
        self.read_sizes: list[int] = []

    async def read(self, size: int) -> bytes:
        self.read_sizes.append(size)
        chunk = self._raw[self._offset:self._offset + size]
        self._offset += len(chunk)
        return chunk


class _OversizedUpload:
    """惰性生成超限字节，避免测试自身先将大文件完整构造在内存中。"""

    def __init__(self, size: int) -> None:
        self.remaining = size
        self.read_sizes: list[int] = []

    async def read(self, size: int) -> bytes:
        self.read_sizes.append(size)
        take = min(size, self.remaining)
        self.remaining -= take
        return b"x" * take


class _UnreadableUpload:
    async def read(self, _size: int) -> bytes:  # pragma: no cover - failure path assertion
        raise AssertionError("明显超限的 Content-Length 不应开始读取文件")


def test_upload_rejects_obviously_oversized_content_length_before_reading():
    request = _Request({"content-length": str(MAX_EVIDENCE_BYTES + _READ_CHUNK_BYTES + 1)})
    with pytest.raises(ValidationError, match="20 MiB"):
        asyncio.run(_read_upload_limited(request, _UnreadableUpload()))


def test_upload_reads_in_fixed_chunks_and_reassembles_allowed_content():
    raw = b"a" * (_READ_CHUNK_BYTES * 2 + 17)
    upload = _ChunkedUpload(raw)
    received = asyncio.run(_read_upload_limited(_Request(), upload))
    assert received == raw
    assert upload.read_sizes == [_READ_CHUNK_BYTES] * 4  # 两完整块、一尾块、EOF


def test_upload_measured_size_over_20mib_is_rejected_even_without_header():
    upload = _OversizedUpload(MAX_EVIDENCE_BYTES + 1)
    with pytest.raises(ValidationError, match="20 MiB") as exc:
        asyncio.run(_read_upload_limited(_Request(), upload))
    assert exc.value.details["max_bytes"] == MAX_EVIDENCE_BYTES
    assert upload.read_sizes and all(size == _READ_CHUNK_BYTES for size in upload.read_sizes)
