"""
로컬 마이크/스피커 입출력 (라즈베리파이가 월패드 '폰' 그 자체 역할을 하기 위한 부분).

- sounddevice(PortAudio)로 USB 사운드카드의 마이크/스피커에 접근합니다.
- PCMU(G.711 u-law) 인코딩/디코딩은 표준 라이브러리 audioop를 우선 사용하고,
  (Python 3.13+ 등에서) audioop가 없으면 순수 파이썬 구현으로 대체합니다.
- sounddevice의 콜백은 PortAudio가 만든 별도 스레드에서 실행되므로,
  asyncio 쪽으로 넘길 때는 loop.call_soon_threadsafe를 씁니다.

사용법 개요:
    device = LocalAudioDevice(sample_rate=8000, frame_ms=20)
    device.start(on_encoded_frame=콜백)   # 콜백(ulaw_bytes) -- 마이크에서 인코딩된 프레임마다 호출
    device.feed_decoded(ulaw_bytes)        # 상대에게서 받은 프레임을 스피커로 재생
    device.stop()
"""
from __future__ import annotations

import base64
import logging
import queue
import struct
import zlib
from typing import Callable, Optional

log = logging.getLogger("audio_io")

try:
    import audioop  # type: ignore
    _HAVE_AUDIOOP = True
except ImportError:
    _HAVE_AUDIOOP = False
    log.warning("audioop 모듈이 없음 (Python 3.13+?) -- 순수 파이썬 G.711 코덱으로 대체합니다")


EncodedFrameCallback = Callable[[bytes], None]


# ---------------------------------------------------------------------------
# G.711 u-law 코덱 (audioop가 없을 때의 폴백)
# ---------------------------------------------------------------------------
_BIAS = 0x84

# 인코딩(선형 PCM16 -> u-law)은 원래 직접 구현한 비트 연산 공식을 썼었는데,
# 표준 audioop.lin2ulaw와 비교 검증해보니 음수 샘플의 약 1.2%에서 결과가
# 1씩 어긋나는 버그가 있었습니다 (경비실기가 "목소리가 안 들린다"고 한 통화의
# 원인 후보 중 하나 -- 정확한 원인인지 별개로, 발견된 이상 반드시 고쳐야 하는
# 버그입니다). 직접 공식을 다시 고치는 대신, 가능한 모든 int16 샘플
# (-32768~32767, 65536개)에 대한 정답을 audioop로 미리 계산해 테이블로 굳혀
# 놓고 조회만 하는 방식으로 바꿔서 100% 정확성을 보장합니다. 원본 65536바이트
# 테이블은 반복 패턴이 많아 zlib으로 684바이트까지 압축되므로 소스에 그대로
# 박아둘 만합니다 (모듈 로드 시 한 번만 압축 해제).
_ULAW_ENCODE_TABLE_B64 = (
    "eNrtwVf8EGIUx+F/iigSiYgWGrKVMkqSklIRQrIjLSlJUR+UMkplpGE0qYRKaAtFISurjdIwIpqU"
    "cfFenZv34lyci9/3eQoKACBWIQCy9gEgqzAAWUUAyNoXgKz9AMgqCkDW/gBkHQBAVjEAsooDkHUg"
    "AFkHAZBVAoCsgwHIKglph0DaoZBWCtIOg7TSkHY4pB0BaWUg7UhIOwrSykLa0ZB2DKSVg7TykFZB"
    "XEVxlcQdK+44cceLqyyuiriq4qqJO0FcdXEnijtJ3MniThF3arDTgp0e7IxgNYLVDHZmsFrBagc7"
    "K9jZwc4Jdm6wOsHqBjsvWD2n853qO13g1MDpQqeGTo2cLnJq7HSxUxOnpk6XODVzau7UIuPSjMsy"
    "WmZcnnFFxpUZrTKuyrg645qM1hnXZrTJuC7j+owbjBuNm4ybjVuMtsatxm1GO+N2o73RwehodDI6"
    "G3cYXZI7k65Jt+SupHtyd9IjuSfpmfRK7k3uS3onfZJ///dPsjfZk/yd/JXsTnYlO5MdyfZkW/Jn"
    "8keyNfk9+c3YYvxq/GL8bPxkbDY2GRuNDcaPxnpjnfGD8b3xnbE2Y03G6oxVGSszVmQsz/g245uM"
    "rzO+yvgyY1nGFxmfZ3yW8anTJ05LnT52+sjpQ6clToudPnB632mR00Kn95zedXrHaYHT28HmB5sX"
    "bG6wOcFmB5sVbGawt4K9GeyNYDOCvR5serBpwaYGe03cq+JeETdF3MviJoubJG6iuJfEvShugrjx"
    "4saJGytujLjR4l6AtOch7TlIexbSRkHaSEgbAWnDIe0ZSBsGaU9D2lOQ9iSkPQFpQyFtCKQNBiDr"
    "cQCyBgGQNRCArMcAyHoUgKxHAMh6GICsAQBk9Qcg6yEAsvoBkNUXgKwHAch6AICs+wEg0H9nTueX"
)
_ULAW_ENCODE_TABLE = zlib.decompress(base64.b64decode(_ULAW_ENCODE_TABLE_B64))
assert len(_ULAW_ENCODE_TABLE) == 65536


def _ulaw2linear_sample(ulaw_byte: int) -> int:
    ulaw_byte = ~ulaw_byte & 0xFF
    sign = ulaw_byte & 0x80
    exponent = (ulaw_byte >> 4) & 0x07
    mantissa = ulaw_byte & 0x0F
    sample = ((mantissa << 3) + _BIAS) << exponent
    sample -= _BIAS
    return -sample if sign else sample


def _pcm16_to_ulaw(pcm16: bytes) -> bytes:
    if _HAVE_AUDIOOP:
        return audioop.lin2ulaw(pcm16, 2)
    count = len(pcm16) // 2
    samples = struct.unpack(f"<{count}h", pcm16[: count * 2])
    return bytes(_ULAW_ENCODE_TABLE[s + 32768] for s in samples)


def _ulaw_to_pcm16(ulaw: bytes) -> bytes:
    if _HAVE_AUDIOOP:
        return audioop.ulaw2lin(ulaw, 2)
    samples = [_ulaw2linear_sample(b) for b in ulaw]
    return struct.pack(f"<{len(samples)}h", *samples)


# ---------------------------------------------------------------------------
# 로컬 오디오 장치
# ---------------------------------------------------------------------------
class LocalAudioDevice:
    def __init__(
        self,
        *,
        sample_rate: int = 8000,
        frame_ms: int = 20,
        input_device=None,
        output_device=None,
    ):
        self.sample_rate = sample_rate
        self.frame_ms = frame_ms
        self.frame_samples = sample_rate * frame_ms // 1000
        self._input_device = input_device
        self._output_device = output_device

        self._loop = None
        self._on_encoded_frame: Optional[EncodedFrameCallback] = None
        # 재생 큐: 항목은 이미 PCM16(bytes)로 디코딩된 프레임
        self._play_queue: "queue.Queue[bytes]" = queue.Queue(maxsize=50)
        self._in_stream = None
        self._out_stream = None

        # 마이크가 실제로 소리를 잡고 있는지 로그만으로 확인하기 위한 진단용
        # 상태 -- "상대는 내 목소리를 못 듣는다"는 신고가 있었는데 RTP 프레임
        # 자체는 정상 개수로 나가고 있어서, 남은 유력한 원인은 (a) Windows가
        # 엉뚱한/음소거된 마이크를 기본 장치로 잡았거나 (b) 마이크 권한이
        # 막혀서 무음만 캡처되는 경우입니다. 프레임 안에 실제 신호가 있는지
        # (최대 진폭) 주기적으로 로그로 남겨서 다음 테스트 때 바로 구분되게 함.
        self._level_frame_count = 0
        self._level_peak_since_log = 0

    def _track_input_level(self, pcm16: bytes) -> None:
        n = len(pcm16) // 2
        if n == 0:
            return
        try:
            samples = struct.unpack(f"<{n}h", pcm16[: n * 2])
        except Exception:
            return
        peak = max(abs(s) for s in samples)
        self._level_peak_since_log = max(self._level_peak_since_log, peak)
        self._level_frame_count += 1

        # 20ms 프레임 기준 약 3초(150프레임)마다 한 번씩 마이크 레벨을 알려줌.
        # int16 풀스케일은 32767이므로, peak가 계속 수십 단위 이하면 사실상
        # 무음(마이크가 안 잡히거나 음소거)일 가능성이 매우 높음.
        if self._level_frame_count % 150 == 0:
            peak = self._level_peak_since_log
            self._level_peak_since_log = 0
            if peak < 50:
                log.warning(
                    "[마이크] 입력 레벨이 거의 무음입니다 (최근 3초 최대 진폭=%d/32767) -- "
                    "마이크가 음소거됐거나 Windows가 엉뚱한 장치를 기본 입력으로 잡았을 "
                    "수 있습니다. config.AUDIO_INPUT_DEVICE로 장치를 명시해보세요.",
                    peak,
                )
            else:
                log.info("[마이크] 입력 레벨 정상 (최근 3초 최대 진폭=%d/32767)", peak)

    # -----------------------------------------------------------------
    def start(self, on_encoded_frame: EncodedFrameCallback) -> None:
        import asyncio

        try:
            import sounddevice as sd
        except ImportError as e:
            raise RuntimeError(
                "sounddevice 패키지가 없습니다. "
                "'pip install sounddevice' (그리고 필요하면 'sudo apt install "
                "libportaudio2') 로 설치하세요."
            ) from e

        self._loop = asyncio.get_running_loop()
        self._on_encoded_frame = on_encoded_frame

        self._in_stream = sd.RawInputStream(
            samplerate=self.sample_rate,
            channels=1,
            dtype="int16",
            blocksize=self.frame_samples,
            device=self._input_device,
            callback=self._input_callback,
        )
        self._out_stream = sd.RawOutputStream(
            samplerate=self.sample_rate,
            channels=1,
            dtype="int16",
            blocksize=self.frame_samples,
            device=self._output_device,
            callback=self._output_callback,
        )
        self._in_stream.start()
        self._out_stream.start()

        # "기본"이라고만 로그에 남기면 실제로 어떤 물리 장치가 잡혔는지 알 수
        # 없어서, 가능하면 sounddevice가 실제로 연 장치의 이름까지 같이 남김
        # (마이크가 엉뚱한 장치로 잡혔는지 확인할 때 유용).
        def _device_desc(explicit, stream_attr):
            if explicit is not None:
                return str(explicit)
            try:
                dev = sd.query_devices(getattr(self._in_stream if stream_attr == "in" else self._out_stream, "device"))
                return f"기본({dev['name']})"
            except Exception:
                return "기본"

        log.info(
            "로컬 오디오 시작 (in=%s out=%s, %dHz, %dms 프레임)",
            _device_desc(self._input_device, "in"),
            _device_desc(self._output_device, "out"),
            self.sample_rate, self.frame_ms,
        )

    # PortAudio 스레드에서 호출됨
    def _input_callback(self, indata, frames, time_info, status) -> None:
        if status:
            log.debug("입력 스트림 상태: %s", status)
        pcm16 = bytes(indata)
        self._track_input_level(pcm16)
        try:
            ulaw = _pcm16_to_ulaw(pcm16)
        except Exception:
            log.exception("인코딩 실패")
            return
        loop = self._loop
        cb = self._on_encoded_frame
        if loop is not None and cb is not None:
            loop.call_soon_threadsafe(cb, ulaw)

    # PortAudio 스레드에서 호출됨
    def _output_callback(self, outdata, frames, time_info, status) -> None:
        if status:
            log.debug("출력 스트림 상태: %s", status)
        needed = frames * 2  # int16 mono
        try:
            pcm16 = self._play_queue.get_nowait()
        except queue.Empty:
            pcm16 = b""
        if len(pcm16) < needed:
            pcm16 = pcm16 + b"\x00" * (needed - len(pcm16))
        elif len(pcm16) > needed:
            pcm16 = pcm16[:needed]
        buf = memoryview(outdata).cast("B")
        buf[:needed] = pcm16

    # asyncio 쪽(메인 루프)에서 호출됨 -- RTP로 받은 ulaw 페이로드를 재생 큐에 넣음
    def feed_decoded(self, ulaw_payload: bytes) -> None:
        try:
            pcm16 = _ulaw_to_pcm16(ulaw_payload)
        except Exception:
            log.exception("디코딩 실패")
            return
        try:
            self._play_queue.put_nowait(pcm16)
        except queue.Full:
            log.debug("재생 큐 꽉 참 -- 프레임 드롭")

    def stop(self) -> None:
        for stream in (self._in_stream, self._out_stream):
            if stream is None:
                continue
            try:
                stream.stop()
                stream.close()
            except Exception:
                log.exception("오디오 스트림 종료 중 오류")
        self._in_stream = None
        self._out_stream = None
        log.info("로컬 오디오 종료")


# ---------------------------------------------------------------------------
# 발신음/통화중음 등 -- 상대에게는 전송되지 않는, 로컬 스피커 전용 안내음
# ---------------------------------------------------------------------------
class TonePlayer:
    """전화 거는 중/통화 실패 등 아직 RTP가 연결되지 않은 구간에서 사용자에게
    청각 피드백을 주기 위한 재생기. sine 톤을 그때그때 계산해서 내보내므로
    numpy 없이도 동작합니다 (audio_io.py 전체가 numpy를 필수로 요구하지
    않도록 하기 위함)."""

    def __init__(self, *, sample_rate: int = 8000, output_device=None):
        self.sample_rate = sample_rate
        self.output_device = output_device
        self._stream = None
        self._pattern: list[tuple[int, int]] = []
        self._pattern_pos = 0
        self._freq = 0
        self._samples_left = 0
        self._phase = 0

    def start(self, pattern: list[tuple[int, int]]) -> None:
        """pattern 예: [(425, 1000), (0, 2000)] -> 425Hz 1초 재생 후 2초 무음을
        반복. (주파수Hz, 지속시간ms) 쌍의 리스트. 주파수 0이면 무음 구간."""
        try:
            import sounddevice as sd
        except ImportError as e:
            raise RuntimeError(
                "sounddevice 패키지가 없습니다. 'pip install sounddevice'로 설치하세요."
            ) from e
        if not pattern:
            raise ValueError("pattern이 비어 있음")

        self._pattern = pattern
        self._pattern_pos = 0
        self._samples_left = 0
        self._phase = 0
        self._stream = sd.RawOutputStream(
            samplerate=self.sample_rate, channels=1, dtype="int16",
            device=self.output_device, callback=self._callback,
        )
        self._stream.start()

    def _next_segment(self) -> None:
        freq_hz, duration_ms = self._pattern[self._pattern_pos % len(self._pattern)]
        self._pattern_pos += 1
        self._freq = freq_hz
        self._samples_left = max(1, self.sample_rate * duration_ms // 1000)
        self._phase = 0  # 구간이 바뀔 때마다 위상 리셋 (무음 구간이라 클릭 영향 미미)

    # PortAudio 스레드에서 호출됨
    def _callback(self, outdata, frames, time_info, status) -> None:
        import math
        import struct

        samples = []
        remaining = frames
        while remaining > 0:
            if self._samples_left <= 0:
                self._next_segment()
            n = min(remaining, self._samples_left)
            if self._freq > 0:
                for i in range(n):
                    t = (self._phase + i) / self.sample_rate
                    samples.append(int(math.sin(2 * math.pi * self._freq * t) * 8000))
            else:
                samples.extend([0] * n)
            self._phase += n
            self._samples_left -= n
            remaining -= n

        buf = struct.pack(f"<{len(samples)}h", *samples)
        out_buf = memoryview(outdata).cast("B")
        out_buf[: len(buf)] = buf

    def stop(self) -> None:
        if self._stream is None:
            return
        try:
            self._stream.stop()
            self._stream.close()
        except Exception:
            log.exception("안내음 스트림 종료 중 오류")
        self._stream = None
