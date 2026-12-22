"""Bounded, process-local progress from server log records."""

from collections import OrderedDict, deque
from contextvars import ContextVar
import logging
import re
from urllib.parse import urlsplit


_LOOPBACK = {"localhost", "127.0.0.1", "::1"}
JOB_ID = r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
_CONTEXT_JOB = ContextVar("console_log_job", default=None)
_JOB_PREFIX = re.compile(rf"^(?:job=|\[작업 )(?P<job>{JOB_ID})(?=[\]\s]|$)")
_TAG = re.compile(r"\[([a-z][a-z0-9-]*)\]")
_TAG_JOB = re.compile(rf"^\s+(?:job=|작업 )(?P<job>{JOB_ID})(?=[\s·]|$)")
_STAGES = {
    "previs-mode": "프리비즈 설계 시작",
    "previs-registry": "객체 레지스트리 확인",
    "previs-adapter": "프리비즈 실행 데이터 준비",
    "previs-feedback": "프리비즈 보정",
    "previs-render": "프리비즈 렌더링",
    "previs-validation": "프리비즈 검증",
    "asset-casting": "캐릭터 에셋 매핑",
    "wardrobe-link": "착용 에셋 매핑",
    "spatial-guide-verification": "공간 가이드 검증",
    "guide-gate": "공간 가이드 사용 판단",
    "hailuo-prompt": "H3 제출 프롬프트 정리",
    "wan-reference": "WAN 참조 전달",
    "video-reference": "영상 참조 준비",
    "video-event-delivery": "장면 연출 준비",
    "voice-trace": "발화 큐 확인",
    "video-object-delivery": "영상 모델 입력 준비",
    "video-validation": "생성 영상 검증",
    "video-download": "영상 다운로드",
}


class ConsoleJobLogs(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.jobs = OrderedDict()

    async def run(self, job_id, operation, *args):
        token = _CONTEXT_JOB.set(job_id)
        try:
            return await operation(*args)
        finally:
            _CONTEXT_JOB.reset(token)

    def emit(self, record):
        text = record.getMessage()
        prefix = _JOB_PREFIX.match(text)
        body = text[prefix.end():].lstrip("] ") if prefix else text
        tag_match = _TAG.match(body)
        tag = tag_match[1] if tag_match else ""
        tagged = _TAG_JOB.match(body[tag_match.end():]) if tag_match else None
        job_id = prefix["job"] if prefix else tagged["job"] if tagged else _CONTEXT_JOB.get()
        if not job_id or not re.fullmatch(JOB_ID, job_id):
            return
        # Publish fixed stage labels only. Prompts, media URLs, provider responses
        # and exception bodies stay in the server log.
        message = _STAGES.get(tag)
        if tag == "model-routing" or tag == "video-model":
            if any(word in body for word in ("fallback", "WAN 전환", "기본 모델 적용")):
                message = "대체 모델 적용"
                if "WAN 전환" in body:
                    message = "WAN으로 전환"
            elif any(word in body for word in ("retry", "재시도")):
                message = "같은 모델로 재시도"
            elif "접수 완료" in body:
                message = "영상 모델 구간 제출 완료"
            else:
                message = "모델 호출 실패" if record.levelno >= logging.WARNING else "모델 실행 설정 확인"
        elif tag in ("voice-provider-trace", "fileupload") or body.startswith("[FileUpload]"):
            message = "공급사 작업 접수" if tag == "voice-provider-trace" else "파일 공개 경로 처리"
        elif prefix and not tag:
            message = next((label for word, label in (
                ("영상 생성 완료", "영상 생성 완료"),
                ("프리비즈 파일 처리 완료", "프리비즈 저장 완료"),
                ("프리비즈 생성 시작", "프리비즈 생성 시작"),
                ("슬롯 대기", "서버 실행 슬롯 대기"),
                ("생성 실패", "생성 실패"),
                ("상태 조회 재개", "공급사 작업 상태 조회 재개"),
                ("완성된 영상을 저장", "최종 영상 저장"),
                ("영상 생성 중", "영상 생성 중"),
            ) if word in body), None)
        if not message:
            return
        entries = self.jobs.setdefault(job_id, deque(maxlen=36))
        self.jobs.move_to_end(job_id)
        if len(self.jobs) > 32:
            self.jobs.popitem(last=False)
        level = record.levelname.lower()
        if not entries or (entries[-1]["message"], entries[-1]["level"]) != (message, level):
            entries.append({"time": record.created, "level": level, "message": message})

    def recent(self, job_id):
        self.acquire()
        try:
            return list(self.jobs.get(job_id, ()))
        finally:
            self.release()


def console_job_logs_enabled(config):
    switch = config.get("CONSOLE_LOCAL_JOB_LOGS")
    if switch is not None:
        return switch == "1"
    try:
        return urlsplit(config.get("JUTSU_FRONTEND_URL") or "").hostname in _LOOPBACK
    except ValueError:
        return False


def local_log_request(request):
    return (request.client is not None and request.client.host in _LOOPBACK
            and request.url.hostname in _LOOPBACK)
