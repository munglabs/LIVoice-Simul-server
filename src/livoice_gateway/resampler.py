"""Stateful linear-interpolation resampler for 16-bit little-endian PCM.

The OpenAI Realtime adapter accepts 24 kHz PCM from clients but the LIVoice
upstream expects 16 kHz, so audio is converted on the fly. The converter is
stateful: fractional read positions and a half-sample carry byte survive
across :meth:`Pcm16Resampler.push` calls, so chunk boundaries do not introduce
discontinuities beyond what one-shot conversion would produce.
"""

from __future__ import annotations

import sys
from array import array

_LITTLE_ENDIAN = sys.byteorder == "little"

_INT16_MIN = -32768
_INT16_MAX = 32767


class Pcm16Resampler:
    """Resample 16-bit LE mono PCM from ``src_rate`` to ``dst_rate``."""

    def __init__(self, src_rate: int = 24000, dst_rate: int = 16000):
        if src_rate <= 0 or dst_rate <= 0:
            raise ValueError("sample rates must be positive integers")
        self._src_rate = src_rate
        self._dst_rate = dst_rate
        self._ratio = src_rate / dst_rate
        self._buf = array("h")
        self._pos = 0.0
        self._carry = b""  # trailing byte of an odd-length chunk

    def reset(self) -> None:
        self._buf = array("h")
        self._pos = 0.0
        self._carry = b""

    @property
    def buffered_samples(self) -> int:
        return len(self._buf)

    def push(self, pcm16: bytes) -> bytes:
        """Feed input PCM16-LE bytes; return the resampled output bytes."""
        if not pcm16:
            return b""

        data = self._carry + pcm16
        if len(data) & 1:
            self._carry = data[-1:]
            data = data[:-1]
        else:
            self._carry = b""

        if data:
            samples = array("h")
            samples.frombytes(data)
            if not _LITTLE_ENDIAN:
                samples.byteswap()
            self._buf.extend(samples)

        buf = self._buf
        n = len(buf)
        pos = self._pos
        ratio = self._ratio
        out = array("h")

        # Only emit samples whose interpolation neighbours are available;
        # the fractional remainder carries over to the next push.
        while pos + 1.0 < n:
            i = int(pos)
            frac = pos - i
            value = buf[i] + (buf[i + 1] - buf[i]) * frac
            ivalue = int(round(value))
            if ivalue > _INT16_MAX:
                ivalue = _INT16_MAX
            elif ivalue < _INT16_MIN:
                ivalue = _INT16_MIN
            out.append(ivalue)
            pos += ratio

        self._pos = pos
        # Drop fully consumed samples, keeping the sample at the current
        # read position so interpolation stays continuous across chunks.
        cut = int(pos)
        if cut > 0:
            del buf[:cut]
            self._pos = pos - cut

        if not _LITTLE_ENDIAN:
            out.byteswap()
        return out.tobytes()
    @property
    def has_partial_sample(self) -> bool:
        """Whether the input ends with an incomplete PCM sample."""
        return bool(self._carry)

    def finish(self) -> bytes:
        """Emit the final sample using endpoint extension and reset state."""
        if self._carry:
            raise ValueError("incomplete PCM16 sample")
        result = b""
        if self._buf:
            last = self._buf[-1]
            result = self.push(int(last).to_bytes(2, "little", signed=True))
        self.reset()
        return result
