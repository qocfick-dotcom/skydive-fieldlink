"""Decode small microphone batches from mobile WebCodecs or the narrowband fallback."""

import av
import numpy as np


def narrow(buf):
    codes = (np.frombuffer(buf, np.uint8).astype(np.float32) - 128) / 127
    samples = np.sign(codes) * np.expm1(np.abs(codes) * np.log(256)) * 32767 / 255
    return np.repeat(np.clip(samples, -32768, 32767).astype("<i2"), 2).tobytes()


class Decoder:
    def __init__(self):
        self.opus = av.CodecContext.create("opus", "r")
        self.opus.sample_rate = 48000
        self.opus.layout = "mono"
        self.opus.open()
        self.convert = av.AudioResampler(format="s16", layout="mono", rate=16000)

    def batch(self, data):
        pcm = bytearray()
        for _ in range(14):
            if not data:
                return bytes(pcm)
            size = int.from_bytes(data[:2], "big")
            if not 0 < size <= min(len(data) - 2, 1275):
                raise ValueError("invalid audio packet")
            for block in self.opus.decode(av.Packet(data[2 : 2 + size])):
                for f in self.convert.resample(block):
                    pcm.extend(bytes(f.planes[0])[: 2 * f.samples])
            data = data[2 + size :]
        raise ValueError("audio batch too large")
