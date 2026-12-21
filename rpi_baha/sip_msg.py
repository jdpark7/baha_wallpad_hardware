"""
아주 가벼운 SIP 메시지 파서/빌더.

범용 SIP 스택이 아니라, 캡처에서 확인된 BSSPAD/C&S MoIP 방언
(레지스트라 없이 IP 대 IP로 직접 통화, INVITE/100/180/200/ACK/BYE 흐름)에
필요한 만큼만 구현합니다.
"""
from __future__ import annotations

import random
import string
from dataclasses import dataclass, field
from typing import Optional

from config import USER_AGENT

CRLF = "\r\n"
ALLOW_HEADER = "INVITE,ACK,CANCEL,BYE,NOTIFY,REFER,REGISTER,OPTIONS,INFO"


def _rand_token(n: int = 8) -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


@dataclass
class SipMessage:
    is_request: bool
    method: Optional[str] = None          # request일 때
    request_uri: Optional[str] = None     # request일 때
    status_code: Optional[int] = None     # response일 때
    reason: Optional[str] = None          # response일 때
    headers: list = field(default_factory=list)  # [(name, value), ...] 순서 보존
    body: bytes = b""

    # ---- 헤더 접근 헬퍼 ----
    def get(self, name: str) -> Optional[str]:
        name_l = name.lower()
        for k, v in self.headers:
            if k.lower() == name_l:
                return v
        return None

    def set(self, name: str, value: str) -> None:
        name_l = name.lower()
        for i, (k, v) in enumerate(self.headers):
            if k.lower() == name_l:
                self.headers[i] = (k, value)
                return
        self.headers.append((name, value))

    # ---- 파싱 ----
    @classmethod
    def parse(cls, raw: bytes) -> "SipMessage":
        if b"\r\n\r\n" in raw:
            head, _, body = raw.partition(b"\r\n\r\n")
        else:
            head, _, body = raw.partition(b"\n\n")
        lines = head.replace(b"\r\n", b"\n").decode("utf-8", errors="replace").split("\n")
        first = lines[0]
        headers = []
        for line in lines[1:]:
            if not line.strip():
                continue
            if ":" not in line:
                continue
            k, _, v = line.partition(":")
            headers.append((k.strip(), v.strip()))

        if first.startswith("SIP/2.0"):
            # status line: SIP/2.0 200 OK
            parts = first.split(" ", 2)
            code = int(parts[1])
            reason = parts[2] if len(parts) > 2 else ""
            msg = cls(is_request=False, status_code=code, reason=reason, headers=headers)
        else:
            # request line: INVITE sip:xxx SIP/2.0
            parts = first.split(" ")
            method = parts[0]
            uri = parts[1] if len(parts) > 1 else ""
            msg = cls(is_request=True, method=method, request_uri=uri, headers=headers)

        # Content-Length 만큼만 body로 취급 (뒤에 쓰레기 바이트가 붙어와도 안전하게)
        cl = None
        for k, v in headers:
            if k.lower() == "content-length":
                try:
                    cl = int(v.strip())
                except ValueError:
                    cl = None
                break
        msg.body = body[:cl] if cl is not None else body
        return msg

    # ---- 직렬화 ----
    def to_bytes(self) -> bytes:
        lines = []
        if self.is_request:
            lines.append(f"{self.method} {self.request_uri} SIP/2.0")
        else:
            lines.append(f"SIP/2.0 {self.status_code} {self.reason}")

        # Content-Length는 body 기준으로 항상 새로 계산
        hdrs = [(k, v) for k, v in self.headers if k.lower() != "content-length"]
        hdrs.append(("Content-Length", str(len(self.body))))

        for k, v in hdrs:
            lines.append(f"{k}: {v}")
        head = CRLF.join(lines) + CRLF + CRLF
        return head.encode("utf-8") + self.body


# ---------------------------------------------------------------------------
# 요청/응답 빌더
# ---------------------------------------------------------------------------

def new_call_id(local_ip: str) -> str:
    return f"WPX{_rand_token(6)}D{random.randint(10**9, 10**10-1)}TU."


def new_branch() -> str:
    return "z9hG4bK-0-" + _rand_token(16)


def build_invite(
    *,
    call_id: str,
    cseq: int,
    from_id: str,
    from_ip: str,
    from_port: int,
    to_id: str,
    to_ip: str,
    to_port: int,
    sdp_body: bytes,
) -> SipMessage:
    """from_ip:from_port 가 to_id@to_ip:to_port 로 거는 INVITE."""
    headers = [
        ("From", f'""<sip:{from_id}@{from_ip}:{from_port}>;tag=0'),
        ("To", f'"{to_id}"<sip:{to_id}@{to_ip}:{to_port}>'),
        ("Call-ID", call_id),
        ("CSeq", f"{cseq} INVITE"),
        ("Via", f"SIP/2.0/UDP {from_ip}:{from_port};branch={new_branch()}"),
        ("Max-Forwards", "70"),
        ("User-Agent", USER_AGENT),
        ("Contact", f"<sip:{from_id}@{from_ip}:{from_port}>"),
        ("Allow", ALLOW_HEADER),
        ("Content-Type", "application/SDP"),
    ]
    return SipMessage(
        is_request=True,
        method="INVITE",
        request_uri=f"sip:{to_id}@{to_ip}:{to_port}",
        headers=headers,
        body=sdp_body,
    )


def build_bye(
    *, call_id: str, cseq: int, from_id: str, from_ip: str, from_port: int,
    to_id: str, to_ip: str, to_port: int, to_tag: str, from_tag: str = "0",
) -> SipMessage:
    """
    다이얼로그 내에서 BYE를 보낼 때는 방향에 따라 태그가 바뀝니다.
    - 우리가 원래 이 다이얼로그의 발신자(INVITE를 보낸 쪽)였다면 from_tag="0"
    - 우리가 원래 착신자(200 OK를 보낸 쪽)였다면 from_tag=우리가 응답할 때 붙였던 태그,
      to_tag="0" (상대가 발신자)
    """
    headers = [
        ("From", f'""<sip:{from_id}@{from_ip}:{from_port}>;tag={from_tag}'),
        ("To", f'"{to_id}"<sip:{to_id}@{to_ip}:{to_port}>;tag={to_tag}'),
        ("Call-ID", call_id),
        ("CSeq", f"{cseq} BYE"),
        ("Via", f"SIP/2.0/UDP {from_ip}:{from_port};branch={new_branch()}"),
        ("Max-Forwards", "70"),
        ("User-Agent", USER_AGENT),
        ("Contact", f"<sip:{from_id}@{from_ip}:{from_port}>"),
    ]
    return SipMessage(
        is_request=True, method="BYE",
        request_uri=f"sip:{to_id}@{to_ip}:{to_port}",
        headers=headers, body=b"",
    )


def get_tag(header_value: Optional[str]) -> str:
    """From/To 헤더 값에서 ;tag=... 부분만 뽑아냄. 없으면 빈 문자열."""
    if not header_value:
        return ""
    for part in header_value.split(";"):
        part = part.strip()
        if part.startswith("tag="):
            return part[len("tag="):]
    return ""


def _extract_uri(header_value: str) -> str:
    """'표시이름 <sip:...>;tag=...' 형태에서 'sip:...' URI만 뽑아냄."""
    if "<" in header_value and ">" in header_value:
        return header_value.split("<", 1)[1].split(">", 1)[0]
    return header_value.split(";")[0].strip()


def build_bye_for_dialog(
    request: SipMessage, *, cseq: int, our_tag: str, from_ip: str, from_port: int,
) -> SipMessage:
    """이미 성립된 다이얼로그를 (원래 그 다이얼로그를 연 INVITE의 착신자였던)
    우리가 끊을 때 쓰는 BYE. request는 그 다이얼로그를 시작한 최초 INVITE
    (상대가 우리에게 보낸 것)입니다 -- 실제 캡처(905호 통화.pcap)로 확인한 바,
    이 시스템은 우리가 새로 ID 기반 헤더를 만드는 대신 원래 INVITE의 From/To를
    그대로 뒤집어 써야 합니다 (ID 기반이 아니라 IP 기반 주소를 쓰는 다이얼로그도
    있어서, 우리가 임의로 재구성하면 형식이 어긋남)."""
    their_from = request.get("From") or ""
    our_to_base = request.get("To") or ""
    if "tag=" not in our_to_base:
        our_to_base = f"{our_to_base};tag={our_tag}"

    headers = [
        ("From", our_to_base),
        ("To", their_from),
        ("Call-ID", request.get("Call-ID")),
        ("CSeq", f"{cseq} BYE"),
        ("Via", f"SIP/2.0/UDP {from_ip}:{from_port};branch={new_branch()}"),
        ("Max-Forwards", "70"),
        ("User-Agent", USER_AGENT),
        ("Contact", f"<sip:{from_ip}@{from_ip}:{from_port}>"),
    ]
    request_uri = _extract_uri(their_from)
    return SipMessage(is_request=True, method="BYE", request_uri=request_uri, headers=headers, body=b"")


def build_cancel(invite: SipMessage) -> SipMessage:
    """우리가 이미 보낸 INVITE(아직 최종 응답 전)를 취소하는 CANCEL.
    Call-ID/To/From/CSeq 번호/최상위 Via를 원래 INVITE 그대로 복사해야 합니다."""
    headers = [
        ("From", invite.get("From")),
        ("To", invite.get("To")),
        ("Call-ID", invite.get("Call-ID")),
        ("CSeq", invite.get("CSeq").split()[0] + " CANCEL"),
        ("Via", invite.get("Via")),
        ("Max-Forwards", "70"),
    ]
    return SipMessage(is_request=True, method="CANCEL", request_uri=invite.request_uri, headers=headers, body=b"")


def build_ack(request: SipMessage, response: SipMessage, *, from_ip: str, from_port: int, from_id: str) -> SipMessage:
    """200 OK 받은 뒤 보내는 ACK. request=우리가 보낸 INVITE, response=상대의 200 OK."""
    headers = [
        ("From", request.get("From")),
        ("To", response.get("To")),
        ("Call-ID", request.get("Call-ID")),
        ("CSeq", request.get("CSeq").split()[0] + " ACK"),
        ("Via", f"SIP/2.0/UDP {from_ip}:{from_port};branch={new_branch()}"),
        ("Contact", request.get("Contact")),
    ]
    return SipMessage(is_request=True, method="ACK", request_uri=request.request_uri, headers=headers, body=b"")


def build_response(
    request: SipMessage, status_code: int, reason: str, *,
    to_tag: Optional[str] = None, contact: Optional[str] = None,
    body: bytes = b"", content_type: Optional[str] = None,
    user_agent: bool = False,
) -> SipMessage:
    """request에 대한 응답. From/To/Call-ID/CSeq/Via를 그대로 복사."""
    to_header = request.get("To") or ""
    if to_tag and "tag=" not in to_header:
        to_header = f"{to_header};tag={to_tag}"

    headers = [
        ("From", request.get("From")),
        ("To", to_header),
        ("Call-ID", request.get("Call-ID")),
        ("CSeq", request.get("CSeq")),
        ("Via", request.get("Via")),
        ("Allow", ALLOW_HEADER),
    ]
    if contact:
        headers.append(("Contact", contact))
    if user_agent:
        headers.append(("User-Agent", USER_AGENT))
    if content_type:
        headers.append(("Content-Type", content_type))

    return SipMessage(is_request=False, status_code=status_code, reason=reason, headers=headers, body=body)
