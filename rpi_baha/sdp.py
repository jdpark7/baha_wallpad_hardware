"""
최소한의 SDP 파서/빌더. 오디오(PCMU 중심) MVP에 필요한 것만 다룹니다.

인터콤측 실제 SDP 예시 (캡처에서 그대로):

    v=0
    o=01010009 8000 8000 IN IP4 10.2.9.5
    s=BSSSHIWP v2.0
    c=IN IP4 10.2.9.5
    t=0 0
    m=audio 4032 RTP/AVP 0 8 101
    a=rtpmap:0 PCMU/8000
    a=rtpmap:8 PCMA/8000
    a=rtpmap:101 telephone-event/8000
    a=fmtp:101 0-15
    a=ptime:20
    a=sendrecv
    m=video 4034 RTP/AVP 34
    a=rtpmap:34 H263/90000
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class ParsedSdp:
    connection_ip: Optional[str]
    audio_port: Optional[int]
    audio_payload_types: list
    video_port: Optional[int]  # None이면 m=video 라인 자체가 없음, 0이면 명시적 거절


def parse_sdp(body: bytes) -> ParsedSdp:
    conn_ip = None
    audio_port = None
    audio_pts: list = []
    video_port = None

    current = None
    for raw_line in body.decode("utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or "=" not in line:
            continue
        key, _, val = line.partition("=")
        if key == "c" and current is None:
            # 세션 레벨 connection
            parts = val.split()
            if len(parts) == 3:
                conn_ip = parts[2]
        elif key == "m":
            parts = val.split()
            media_type = parts[0]
            port = int(parts[1])
            if media_type == "audio":
                current = "audio"
                audio_port = port
                audio_pts = parts[3:]
            elif media_type == "video":
                current = "video"
                video_port = port
            else:
                current = "other"

    return ParsedSdp(
        connection_ip=conn_ip,
        audio_port=audio_port,
        audio_payload_types=audio_pts,
        video_port=video_port,
    )


def _video_lines(video_port: int | None, video_send: bool) -> list[str]:
    """video_port가 있으면 우리 자체 JPEG 기반 영상(PT 26, video_media.py 참고)을
    실제 포트로 제안/수락. 실물 경비실기/로비폰이 쓰는 H.263과는 호환되지
    않으므로 video_port가 없을 때만 기존처럼 표준 방식 명시 거절(m=video 0)을
    씁니다 -- config.VIDEO_ENABLED가 False인 실물 배포 환경에서는 항상 이쪽."""
    if video_port:
        direction = "sendrecv" if video_send else "recvonly"
        return [f"m=video {video_port} RTP/AVP 26", "a=rtpmap:26 JPEG/90000", f"a={direction}"]
    return []


def build_answer_sdp(
    self_ip: str, audio_port: int, *,
    reject_video: bool = True, video_port: int | None = None, video_send: bool = False,
) -> bytes:
    """
    MVP(오디오 전용) 응답용 SDP.
    실제 세대 월패드가 보낸 200 OK를 캡처(905호 통화.pcap)해서 그대로 맞춘
    형식입니다 (o=/s= 라인, m=audio에 101(telephone-event) 포함, 미디어 레벨
    c= 라인 중복 등 -- 전부 실제 캡처에서 그대로 나온 것). video_port를
    안 주면(기본) 표준 방식대로 m=video 0 으로 명시 거절합니다.
    """
    lines = [
        "v=0",
        f"o=00000000 8000 8000 IN IP4 {self_ip}",
        "s=BSSSHIWP v2.0",
        f"c=IN IP4 {self_ip}",
        "t=0 0",
        f"m=audio {audio_port} RTP/AVP 0 101",
        f"c=IN IP4 {self_ip}",
        "a=rtpmap:101 telephone-event/8000",
        "a=rtpmap:0 PCMU/8000",
        "a=fmtp:101 0-15",
        "a=ptime:20",
        "a=sendrecv",
    ]
    video = _video_lines(video_port, video_send)
    if video:
        lines += video
    elif reject_video:
        lines += ["m=video 0 RTP/AVP 34", "a=rtpmap:34 H263/90000"]
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def build_offer_sdp(
    self_ip: str, audio_port: int, *,
    self_id: str = "00000000", video_port: int | None = None, video_send: bool = False,
) -> bytes:
    """이쪽에서 먼저 INVITE를 걸 때 쓰는 offer SDP (오디오 기본, video_port를
    주면 영상도 함께 제안)."""
    lines = [
        "v=0",
        f"o={self_id} 8000 8000 IN IP4 {self_ip}",
        "s=BSSSHIWP v2.0",
        f"c=IN IP4 {self_ip}",
        "t=0 0",
        f"m=audio {audio_port} RTP/AVP 0 8 101",
        "a=rtpmap:0 PCMU/8000",
        "a=rtpmap:8 PCMA/8000",
        "a=rtpmap:101 telephone-event/8000",
        "a=fmtp:101 0-15",
        "a=ptime:20",
        "a=sendrecv",
    ]
    lines += _video_lines(video_port, video_send)
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")
