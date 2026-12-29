#!/usr/bin/env python3
"""Exact 12-bit 3-wise Binary Fuse Filter (Graf & Lemire, ACM JEA 2022).

Provides immutable, build-time static membership filtering for non-loadable
chromatin container indexes with ~1.70 bytes/key overhead (1.13x capacity factor
at 12-bit fingerprints, false-positive rate epsilon = 2^-12 ~= 2.44e-4, and
guaranteed zero false negatives).

Wire format (little-endian):
  magic        : 4 B   b"BF3F"
  version      : 1 B   1
  fp_bits      : 1 B   12
  reserved     : 2 B   0
  seed         : 8 B   uint64
  segment_len  : 4 B   uint32 (power of 2)
  seg_count_len: 4 B   uint32 (segment_count_length)
  array_len    : 4 B   uint32 (number of 12-bit slots)
  packed_fps   : ceil(array_len * 12 / 8) bytes (2 slots packed per 3 bytes)
"""

from __future__ import annotations

import hashlib
import math
import struct
from dataclasses import dataclass
from typing import Iterable

BF3_MAGIC = b"BF3F"
BF3_VERSION = 1
BF3_FP_BITS = 12
BF3_FP_MASK = (1 << BF3_FP_BITS) - 1
MASK64 = (1 << 64) - 1


def _mix64(x: int) -> int:
    """MurmurHash3 64-bit finalizer (bijective)."""
    x &= MASK64
    x ^= x >> 33
    x = (x * 0xFF51AFD7ED558CCD) & MASK64
    x ^= x >> 33
    x = (x * 0xC4CEB9FE1A85EC53) & MASK64
    x ^= x >> 33
    return x


def _hash_key_bytes(key: bytes) -> int:
    """Deterministic 64-bit key pre-hash via SHA-256 truncation."""
    digest = hashlib.sha256(key).digest()
    return struct.unpack("<Q", digest[:8])[0]


def _rotl64(x: int, r: int) -> int:
    return ((x << r) | (x >> (64 - r))) & MASK64


def _mulhi64(a: int, b: int) -> int:
    return (a * b) >> 64


def _calculate_segment_length(arity: int, size: int) -> int:
    if size <= 1:
        return 4
    if arity == 3:
        exp = int(math.floor(math.log(size) / math.log(3.33) + 2.25))
        return 1 << max(2, min(exp, 18))
    raise ValueError(f"Unsupported arity: {arity}")


def _calculate_size_factor(arity: int, size: int) -> float:
    if arity == 3:
        if size <= 2:
            return 2.5
        val = 0.875 + 0.25 * math.log(1_000_000.0) / math.log(max(size, 2))
        return max(1.125, val)
    raise ValueError(f"Unsupported arity: {arity}")


def _pack_12bit(slots: list[int]) -> bytes:
    """Pack list of 12-bit integers (2 slots -> 3 bytes, little-endian)."""
    n = len(slots)
    out = bytearray((n * 3 + 1) // 2)
    j = 0
    i = 0
    while i + 1 < n:
        a = slots[i] & 0xFFF
        b = slots[i + 1] & 0xFFF
        out[j] = a & 0xFF
        out[j + 1] = ((a >> 8) & 0x0F) | ((b & 0x0F) << 4)
        out[j + 2] = (b >> 4) & 0xFF
        i += 2
        j += 3
    if i < n:
        a = slots[i] & 0xFFF
        out[j] = a & 0xFF
        out[j + 1] = (a >> 8) & 0x0F
    return bytes(out)


def _get_12bit(packed: bytes, idx: int) -> int:
    """O(1) 12-bit slot read directly from packed bytes (no full unpack)."""
    pair = idx >> 1
    base = pair * 3
    if (idx & 1) == 0:
        return packed[base] | ((packed[base + 1] & 0x0F) << 8)
    return ((packed[base + 1] >> 4) & 0x0F) | (packed[base + 2] << 4)


@dataclass(frozen=True)
class BinaryFuse12:
    """Immutable 12-bit 3-wise Binary Fuse Filter supporting direct packed queries."""

    seed: int
    segment_len: int
    segment_len_mask: int
    segment_count_len: int
    array_len: int
    packed_fps: bytes

    def _triple(self, key_u64: int) -> tuple[int, int, int, int]:
        h = _mix64(key_u64 ^ self.seed)
        seg_mask = self.segment_len_mask
        seg_len = self.segment_len
        h0 = _mulhi64(h, self.segment_count_len)
        h1 = h0 + seg_len
        h2 = h1 + seg_len
        h1 ^= (h >> 18) & seg_mask
        h2 ^= h & seg_mask
        fp = (h ^ (h >> 32)) & BF3_FP_MASK
        return h0, h1, h2, fp

    def contains_u64(self, key_u64: int) -> bool:
        if self.array_len == 0:
            return False
        h0, h1, h2, fp = self._triple(key_u64)
        p = self.packed_fps
        return ((_get_12bit(p, h0) ^ _get_12bit(p, h1) ^ _get_12bit(p, h2)) & BF3_FP_MASK) == fp

    def contains(self, key: bytes | str) -> bool:
        raw = key.encode("utf-8") if isinstance(key, str) else key
        return self.contains_u64(_hash_key_bytes(raw))

    def to_bytes(self) -> bytes:
        hdr = struct.pack(
            "<4sBBHQIII",
            BF3_MAGIC,
            BF3_VERSION,
            BF3_FP_BITS,
            0,
            self.seed,
            self.segment_len,
            self.segment_count_len,
            self.array_len,
        )
        return hdr + self.packed_fps

    @classmethod
    def from_bytes(cls, data: bytes) -> BinaryFuse12:
        if len(data) < 28:
            raise ValueError("Truncated BinaryFuse12 header")
        magic, ver, fp_bits, resv, seed, seg_len, seg_count_len, array_len = struct.unpack(
            "<4sBBHQIII", data[:28]
        )
        if magic != BF3_MAGIC or ver != BF3_VERSION or fp_bits != BF3_FP_BITS or resv != 0:
            raise ValueError(f"Invalid BinaryFuse12 header: magic={magic!r} ver={ver} bits={fp_bits}")
        if array_len == 0:
            if seed != 0 or seg_len != 0 or seg_count_len != 0 or len(data) != 28:
                raise ValueError("Non-canonical empty BinaryFuse12 header")
        else:
            if array_len > 16_000_000:
                raise ValueError(f"BinaryFuse12 array_len exceeds safety cap: {array_len}")
            if seg_len < 4 or seg_len > (1 << 18) or (seg_len & (seg_len - 1)) != 0:
                raise ValueError(f"Invalid segment_len={seg_len} (must be power of 2 in [4, 2^18])")
            if seg_count_len == 0 or (seg_count_len % seg_len) != 0 or seg_count_len + 2 * seg_len != array_len:
                raise ValueError("BinaryFuse12 segment geometry invalid for array_len")
        expected_packed = (array_len * 3 + 1) // 2
        if len(data) != 28 + expected_packed:
            raise ValueError(
                f"BinaryFuse12 length mismatch: expected {28 + expected_packed}, got {len(data)}"
            )
        if (array_len & 1) == 1 and (data[-1] & 0xF0) != 0:
            raise ValueError("Non-zero unused upper nibble in odd-length BinaryFuse12")
        return cls(
            seed=seed,
            segment_len=seg_len,
            segment_len_mask=seg_len - 1 if seg_len > 0 else 0,
            segment_count_len=seg_count_len,
            array_len=array_len,
            packed_fps=data[28:],
        )

    @classmethod
    def build(cls, keys: Iterable[bytes | str], max_attempts: int = 64) -> BinaryFuse12:
        """Build an exact 12-bit 3-wise Binary Fuse Filter via peeling."""
        uniq_u64 = sorted(
            {
                _hash_key_bytes(k.encode("utf-8") if isinstance(k, str) else k)
                for k in keys
            }
        )
        n = len(uniq_u64)
        if n == 0:
            return cls(
                seed=0,
                segment_len=0,
                segment_len_mask=0,
                segment_count_len=0,
                array_len=0,
                packed_fps=b"",
            )

        seg_len = _calculate_segment_length(3, n)
        seg_mask = seg_len - 1
        size_factor = _calculate_size_factor(3, n)
        # Small key sets need a tiny extra slack for guaranteed 3-wise peeling
        if n < 64:
            capacity = max(int(math.ceil(n * size_factor)), n + 12)
        else:
            capacity = int(round(n * size_factor))
        seg_count = (capacity + seg_len - 1) // seg_len - 2
        if seg_count < 1:
            seg_count = 1
        array_len = (seg_count + 2) * seg_len
        seg_count_len = seg_count * seg_len

        seed = 0x726B2B9D438B9D4D
        for attempt in range(max_attempts):
            if attempt > 0:
                seed = _mix64(seed + 0x9E3779B97F4A7C15 + attempt)
            # If repeated retries occur on very small/adversarial sets, widen by 1 segment
            if attempt in (16, 32, 48):
                seg_count += 1
                array_len = (seg_count + 2) * seg_len
                seg_count_len = seg_count * seg_len

            t2count = [0] * array_len
            t2hash = [0] * array_len

            # Insert all keys into 3-hypergraph
            for k in uniq_u64:
                h = _mix64(k ^ seed)
                h0 = _mulhi64(h, seg_count_len)
                h1 = (h0 + seg_len) ^ ((h >> 18) & seg_mask)
                h2 = (h0 + 2 * seg_len) ^ (h & seg_mask)
                t2count[h0] += 4
                t2hash[h0] ^= h
                t2count[h1] += 4
                t2count[h1] ^= 1
                t2hash[h1] ^= h
                t2count[h2] += 4
                t2count[h2] ^= 2
                t2hash[h2] ^= h

            # Queue all degree-1 vertices
            alone = [i for i in range(array_len) if (t2count[i] >> 2) == 1]
            reverse_order = [0] * n
            reverse_h = [0] * n
            rev_idx = 0
            q_head = 0
            while q_head < len(alone):
                idx = alone[q_head]
                q_head += 1
                if (t2count[idx] >> 2) != 1:
                    continue
                h = t2hash[idx]
                found = t2count[idx] & 3
                reverse_order[rev_idx] = h
                reverse_h[rev_idx] = found
                rev_idx += 1

                h0 = _mulhi64(h, seg_count_len)
                h1 = (h0 + seg_len) ^ ((h >> 18) & seg_mask)
                h2 = (h0 + 2 * seg_len) ^ (h & seg_mask)

                if found != 0:
                    t2count[h0] -= 4
                    t2hash[h0] ^= h
                    if (t2count[h0] >> 2) == 1:
                        alone.append(h0)
                if found != 1:
                    t2count[h1] -= 4
                    t2count[h1] ^= 1
                    t2hash[h1] ^= h
                    if (t2count[h1] >> 2) == 1:
                        alone.append(h1)
                if found != 2:
                    t2count[h2] -= 4
                    t2count[h2] ^= 2
                    t2hash[h2] ^= h
                    if (t2count[h2] >> 2) == 1:
                        alone.append(h2)
                t2count[idx] = 0

            if rev_idx != n:
                continue

            # Assign 12-bit fingerprints in reverse peeling order
            fps = [0] * array_len
            for i in range(n - 1, -1, -1):
                h = reverse_order[i]
                found = reverse_h[i]
                h0 = _mulhi64(h, seg_count_len)
                h1 = (h0 + seg_len) ^ ((h >> 18) & seg_mask)
                h2 = (h0 + 2 * seg_len) ^ (h & seg_mask)
                fp = (h ^ (h >> 32)) & BF3_FP_MASK
                if found == 0:
                    fps[h0] = (fp ^ fps[h1] ^ fps[h2]) & BF3_FP_MASK
                elif found == 1:
                    fps[h1] = (fp ^ fps[h0] ^ fps[h2]) & BF3_FP_MASK
                else:
                    fps[h2] = (fp ^ fps[h0] ^ fps[h1]) & BF3_FP_MASK

            return cls(
                seed=seed,
                segment_len=seg_len,
                segment_len_mask=seg_mask,
                segment_count_len=seg_count_len,
                array_len=array_len,
                packed_fps=_pack_12bit(fps),
            )

        raise RuntimeError(f"BinaryFuse12 peeling failed after {max_attempts} attempts for n={n}")
