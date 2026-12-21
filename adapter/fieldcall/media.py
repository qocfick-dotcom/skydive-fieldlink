"""Local speech and image processing. No upload or on-disk capture."""

import asyncio
from collections import deque
import io
import time
from fractions import Fraction
import numpy as np
from aiortc import AudioStreamTrack
from av import AudioFrame
from PIL import Image, ImageOps
from freefall.live.base import resample_pcm16


class VoiceOut(AudioStreamTrack):
    def __init__(self):
        super().__init__()
        self.buf = bytearray()
        self.t0 = None
        self.pts = 0

    def add(self, samples, rate=16000):
        if len(self.buf) < 48000 * 20:
            self.buf.extend(resample_pcm16(samples, rate, 48000))

    async def recv(self):
        if self.t0 is None:
            self.t0 = time.monotonic()
        await asyncio.sleep(max(0, self.t0 + self.pts / 48000 - time.monotonic()))
        if time.monotonic() - self.t0 - self.pts / 48000 > 0.16:
            self.t0 = time.monotonic() - self.pts / 48000
        data = bytes(self.buf[:1920])
        del self.buf[:1920]
        frame = AudioFrame(format="s16", layout="mono", samples=960)
        frame.planes[0].update(data.ljust(1920, b"\0"))
        frame.sample_rate, frame.time_base, frame.pts = 48000, Fraction(1, 48000), self.pts
        self.pts += 960
        return frame


def say(line):
    """Render SAPI to an in-memory PCM stream. Never route it to the PC speaker."""
    import pythoncom
    from win32com.client import Dispatch

    pythoncom.CoInitialize()
    try:
        voice = Dispatch("SAPI.SpVoice")
        cn = voice.GetVoices("Language=804")
        if cn.Count:
            voice.Voice = cn.Item(0)
        voice.Rate = 2
        stream = Dispatch("SAPI.SpMemoryStream")
        fmt = Dispatch("SAPI.SpAudioFormat")
        fmt.Type = 18  # SAFT16kHz16BitMono
        stream.Format = fmt
        voice.AllowAudioOutputFormatChangesOnNextSet = False
        voice.AudioOutputStream = stream
        voice.Speak(line[:135], 16)  # SVSFIsNotXML
        return bytes(stream.GetData())
    finally:
        pythoncom.CoUninitialize()


def mobile_audio(pcm, rate=24000):
    """A seekable MP3 chunk includes LAME delay and end trim for gapless Web Audio."""
    import av

    target = io.BytesIO()
    with av.open(target, mode="w", format="mp3") as output:
        stream = output.add_stream("libmp3lame", rate=rate)
        stream.codec_context.layout = "mono"
        stream.codec_context.bit_rate = 24000
        frame = AudioFrame.from_ndarray(
            np.frombuffer(pcm, dtype="<i2").reshape(1, -1), format="s16", layout="mono"
        )
        frame.sample_rate = rate
        for packet in stream.encode(frame):
            output.mux(packet)
        for packet in stream.encode():
            output.mux(packet)
    return target.getvalue()


def voice_clip(text):
    """Render on this PC and send a compact MPEG voice message to mobile Web Audio."""
    pcm = b"".join(say(text[n : n + 135]) for n in range(0, len(text), 135))
    if not pcm:
        raise ValueError("empty voice")
    return mobile_audio(pcm, 16000)


class Segmenter:
    """Per-call, short pre-roll, speech start for barge-in and endpoint for ASR."""

    def __init__(self):
        self.pre = deque(maxlen=15)
        self.active = False
        self.silent = self.high = 0
        self.talk = bytearray()
        self.floor = 0.002
        # Pre-compute the window. Keep a slow estimate of the idle speech-band floor.
        self.window = np.hanning(320).astype(np.float32)

    def push(self, buf):
        # One 20 ms frame, 16 kHz mono.
        a = np.frombuffer(buf, np.int16).astype(np.float32) / 32768
        if len(a) != 320:
            raise ValueError("Expected one 20 ms frame at 16 kHz")
        a -= a.mean()
        power = np.abs(np.fft.rfft(a * self.window)) ** 2
        # 50 Hz bins. Reject fan rumble, microphone DC and high-frequency impacts.
        band = float(power[5:73].sum())
        ratio = band / max(1e-9, float(power.sum()))
        energy = float(np.sqrt(np.mean(a * a))) * ratio ** 0.5
        if not self.active:
            self.pre.append(buf)
            strong = ratio >= 0.40 and energy > max(0.009, self.floor * 3.0)
            if not strong:
                self.floor = 0.96 * self.floor + 0.04 * min(0.04, energy)
            self.high = self.high + 1 if strong else 0
            if self.high >= 4:
                self.active = True
                self.talk.extend(b"".join(self.pre))
                self.pre.clear()
                return "start", None
        else:
            self.talk.extend(buf)
            weak = ratio < 0.18 or energy < max(0.006, self.floor * 1.7)
            self.silent = self.silent + 1 if weak else 0
            if self.silent >= 24 or len(self.talk) >= 32000 * 13:
                data = bytes(self.talk)
                self.active = False
                self.high = self.silent = 0
                self.talk.clear()
                return "end", data
        return "", None


class Speech:
    def __init__(self, folder):
        from faster_whisper import WhisperModel

        self.model = WhisperModel(
            str(folder),
            local_files_only=True,
            device="cpu",
            compute_type="int8",
            cpu_threads=4,
            num_workers=1,
        )

    def hear(self, buf):
        a = np.frombuffer(buf, np.int16).astype(np.float32) / 32768
        if len(a) < 4800:
            return ""
        segments, _ = self.model.transcribe(
            a,
            language="zh",
            beam_size=2,
            best_of=1,
            temperature=0,
            initial_prompt="工厂点位，复位按钮，启动，停止，阀岛，伺服，报警，线号，触摸屏。",
            condition_on_previous_text=False,
            without_timestamps=True,
            vad_filter=True,
            vad_parameters={"min_speech_duration_ms": 140, "threshold": 0.4, "speech_pad_ms": 160},
        )
        result = "".join(s.text for s in segments if s.no_speech_prob < 0.75 and s.avg_logprob > -1.35)
        return result.strip().strip("，。")


CATEGORIES = {
    "阀岛": "a bank of solenoid pneumatic valves with many air hoses",
    "传感器": "industrial proximity sensor or photoelectric sensor on a machine",
    "气缸": "linear pneumatic cylinder with piston rod and air tube",
    "端子排": "terminal blocks with electric wires and cable number tags in a control panel",
    "铭牌": "a metal machine nameplate with printed serial number and barcode",
    "PLC 模块": "programmable logic controller modules mounted on a DIN rail",
    "按钮": "green and red push buttons and rotary switches on a control panel",
    "伺服驱动": "industrial servo motor drive inverter",
    "屏幕": "a computer screen showing software",
    "其他": "a photo of a room or a person, unrelated object",
}


class Vision:
    def __init__(self, folder):
        from rapidocr_onnxruntime import RapidOCR

        self.ocr = RapidOCR(
            intra_op_num_threads=2, inter_op_num_threads=1, det_limit_type="max", det_limit_side_len=1152
        )
        self.clip = None
        self.problem = ""
        try:
            if not (folder / "tokenizer.json").is_file():
                self.problem = "未配置外观模型"
                return
            import onnxruntime as ort
            from tokenizers import Tokenizer

            opt = ort.SessionOptions()
            opt.intra_op_num_threads = 2
            opt.inter_op_num_threads = 1

            def load(s):
                return ort.InferenceSession(
                    str(folder / (s + "_model_quantized.onnx")), opt, providers=["CPUExecutionProvider"]
                )

            tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
            encoder = load("text")
            vectors = [
                encoder.run(None, {"input_ids": np.array([tokenizer.encode(t).ids], np.int64)})[0][0]
                for t in CATEGORIES.values()
            ]
            self.vectors = np.array(vectors)
            self.vectors /= np.linalg.norm(self.vectors, axis=1, keepdims=True)
            self.clip = load("vision")
        except Exception as e:
            self.problem = type(e).__name__

    def read(self, jpeg):
        with Image.open(io.BytesIO(jpeg)) as raw:
            if raw.format not in ("JPEG", "PNG", "WEBP") or raw.width * raw.height > 18000000:
                raise ValueError("照片格式或尺寸不合适")
            pic = ImageOps.exif_transpose(raw).convert("RGB")
        pic.thumbnail((1680, 1680))
        category = ""
        score = 0.0
        if self.clip:
            im = np.asarray(ImageOps.fit(pic, (224, 224), method=Image.Resampling.BICUBIC)) / 255.0
            im = (im - [0.48145466, 0.4578275, 0.40821073]) / [0.26862954, 0.26130258, 0.27577711]
            feat = self.clip.run(None, {"pixel_values": im.transpose(2, 0, 1)[None].astype("float32")})[
                0
            ][0]
            logits = self.vectors @ (feat / np.linalg.norm(feat))
            scores = np.exp(100 * (logits - logits.max()))
            score = float(scores.max() / scores.sum())
            if score >= 0.44 and logits.max() > 0.17:
                category = list(CATEGORIES)[int(logits.argmax())]
        result, _ = self.ocr(np.asarray(pic)[:, :, ::-1].copy())
        words = [
            line.strip()[:70]
            for _, line, confidence in (result or [])
            if confidence >= 0.58 and line.strip()
        ]
        return {
            "words": words[:45],
            "category": category if category != "其他" else "",
            "score": round(score, 2),
        }
