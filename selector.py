"""Choose only reviewed local images; the text model supplies an emotion tag."""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
import re
import time


TAGS = ("无语", "嘲讽", "发癫", "开心", "安慰", "嘴硬")
_MARKER = re.compile(r"\[\[meme:([^\]\n]{0,32})\]\]")
_SERIOUS = re.compile(
    r"自杀|自残|不想活|想死|急救|住院|报警|被骚扰|被威胁|"
    r"难过|崩溃|抑郁|焦虑|委屈|难受|面试没过|生病|"
    r"认真说|说正事|别闹|别整活|不要玩梗|别玩梗|"
    r"(?:别|不要|不许)发(?:图|表情)|解题|推导|讲解|解释一下|报错"
)


def strip_marker(text: str) -> tuple[str, str | None]:
    """Remove control markers even if a tag is unknown or no image can be sent."""
    tag = next((m[1] for m in _MARKER.finditer(text) if m[1] in TAGS), None)
    return _MARKER.sub("", text), tag


class MemeSelector:
    def __init__(self, cooldown: float = 90, reuse_cooldown: float = 3600):
        self.cooldown = cooldown
        self.reuse_cooldown = reuse_cooldown
        self._last_sent: OrderedDict[str, float] = OrderedDict()

    def choose(
        self,
        tag: str | None,
        candidates: list[dict],
        session: str,
        context: str,
        now: float | None = None,
    ) -> dict | None:
        now = time.time() if now is None else now
        if tag not in TAGS or _SERIOUS.search(context):
            return None
        previous = self._last_sent.get(session)
        if previous is not None and now - previous < self.cooldown:
            return None
        eligible = []
        for item in candidates:
            if not item.get("favorite") or tag not in item.get("tags", []):
                continue
            last_used = item.get("last_used") or 0
            if last_used and now - last_used < self.reuse_cooldown:
                continue
            if not Path(item["path"]).is_file():
                continue
            eligible.append(item)
        if not eligible:
            return None
        choice = min(eligible, key=lambda item: (item.get("last_used") or 0, item["digest"]))
        self._last_sent[session] = now
        self._last_sent.move_to_end(session)
        while len(self._last_sent) > 256:
            self._last_sent.popitem(last=False)
        return choice
