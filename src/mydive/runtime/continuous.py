"""LLM filter for continuous Whisper listening.

The filter receives a possibly imperfect Whisper transcript and returns one of:
- ``ignore`` — clearly not a request for MyDive;
- ``clarify`` — probably a request, but ambiguous/misheard; ask the user;
- ``command`` — clear enough; send the normalized command to the agent.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Callable

from ..config import Config
from ..llm import create_llm
from ..llm.base import LLMClient, LLMResponse

DEFAULT_CONTINUOUS_FILTER_CRITERION = (
    "Реагируй на команды и вопросы, адресованные голосовому ассистенту MyDive "
    "(в том числе с обращением «Компьютер», «MyDive», «Ассистент»): управление компьютером, "
    "файлами, браузером, программами, окнами, памятью, напоминания, поиск информации, "
    "погода/время и подобные задачи. Игнорируй разговоры людей между собой, речь телевизора, "
    "видео, музыки или подкаста, бытовые просьбы к человеку рядом («передай соль», "
    "«закрой окно, а то холодно»), обрывки фраз, шум и неречевые звуки."
)

_ADDRESS_PREFIX_RE = re.compile(
    r"^\s*(?:компьютер|my\s*dive|май\s*dive|майдав|ассистент|джарвис)\b[\s,:!—–\-]*",
    flags=re.IGNORECASE,
)


def build_continuous_filter_prompt(criterion: str | None = None) -> str:
    rules = " ".join(str(criterion or "").split()).strip()
    if not rules:
        rules = DEFAULT_CONTINUOUS_FILTER_CRITERION
    return f"""Ты — фильтр голосовых запросов для голосового ассистента MyDive.

Критерий пользователя (что считать запросом к MyDive, а что игнорировать):
{rules}

Важно про распознавание речи:
- Текст получен автоматическим распознаванием Whisper и может быть неточным: слова могут быть созвучными, но не теми, что сказал пользователь; возможны пропуски, искажения и ошибки пунктуации.
- Не отклоняй фразу только из-за странного слова: предположи, что пользователь хотел сказать, опираясь на смысл, критерий и типичные команды ассистенту.
- Если очевидно, что это команда, но одно слово распознано созвучно неверно (например, «закрой хром» вместо «закрой Chrome»), восстанови намерение пользователя и передай исправленную команду.

Важно про уточнение:
- В первой версии фильтр не получает историю диалога и оценивает только текущую фразу и критерий.
- Если ниже передан блок «Уточнение» (исходная фраза, вопрос ассистента и ответ пользователя), учитывай его только чтобы понять ответ на уточняющий вопрос: подтверждение или исправление — command с итоговым намерением; непонятный ответ — clarify; не команда — ignore.

Прими одно из трёх решений:
- "ignore" — явно не подходит под критерий: разговор людей между собой, телевизор/видео/музыка, бытовая просьба к другому человеку, шум, обрывок. Такое отфильтровывается сразу.
- "clarify" — скорее всего это запрос к ассистенту, но фраза неоднозначна или могла быть услышана неточно; нужно переспросить и уточнить. В clarify_question напиши один короткий естественный вопрос на русском, который можно озвучить пользователю; если есть догадка — предложи её (например: «Вы просили открыть браузер?» или «Уточните, пожалуйста, что вы хотели сделать?»).
- "command" — явно подходит под критерий и распознано достаточно надёжно (или очевидная созвучная ошибка легко исправляется по смыслу); сразу отправляй в работу. В command запиши краткую команду для MyDive в понятном виде, без обращения «Компьютер/MyDive/Ассистент» и без пояснений.

Верни только валидный JSON-объект без markdown и без текста вокруг:
{{"decision":"ignore|clarify|command","command":"","clarify_question":"","confidence":0.0,"reason":"кратко почему"}}"""


def _strip_code_fences(text: str) -> str:
    value = str(text or "").strip()
    value = re.sub(r"^```(?:json)?\s*", "", value, flags=re.IGNORECASE)
    value = re.sub(r"\s*```$", "", value)
    return value.strip()


def _extract_json_object(text: str) -> dict[str, Any] | None:
    cleaned = _strip_code_fences(text)
    try:
        value = json.loads(cleaned)
        if isinstance(value, dict):
            return value
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if not match:
        return None
    try:
        value = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def sanitize_continuous_command(text: str) -> str:
    command = " ".join(str(text or "").strip().strip('"\'').split())
    command = _ADDRESS_PREFIX_RE.sub("", command).strip()
    if command and command[-1] in ",;:":
        command = command[:-1].rstrip()
    return command


def parse_filter_response(content: str, *, transcript: str = "") -> dict[str, Any]:
    raw = _extract_json_object(content)
    if raw is None:
        return {
            "decision": "ignore",
            "command": "",
            "clarify_question": "",
            "confidence": 0.0,
            "reason": "LLM вернула невалидный JSON",
            "parse_error": True,
        }
    decision_raw = str(
        raw.get("decision")
        or raw.get("action")
        or raw.get("verdict")
        or ""
    ).strip().lower()
    if decision_raw not in {"ignore", "clarify", "command"}:
        if "clarify" in decision_raw or raw.get("needs_clarification"):
            decision_raw = "clarify"
        elif "is_command" in raw:
            decision_raw = "command" if bool(raw.get("is_command")) else "ignore"
        else:
            decision_raw = "ignore"
    confidence_raw = raw.get("confidence", 0.0)
    try:
        confidence = max(0.0, min(1.0, float(confidence_raw)))
    except (TypeError, ValueError):
        confidence = 0.0
    command = sanitize_continuous_command(str(raw.get("command") or ""))
    clarify_question = " ".join(str(raw.get("clarify_question") or raw.get("question") or "").split()).strip()
    if decision_raw == "command" and not command:
        command = sanitize_continuous_command(transcript)
    if decision_raw == "clarify" and not clarify_question:
        clarify_question = "Уточните, пожалуйста, что вы хотели сделать?"
    if decision_raw != "command":
        command = ""
    if decision_raw != "clarify":
        clarify_question = ""
    return {
        "decision": decision_raw,
        "command": command,
        "clarify_question": clarify_question,
        "confidence": confidence,
        "reason": str(raw.get("reason") or "").strip(),
    }


def _response_text(response: Any) -> str:
    if isinstance(response, str):
        return response
    content = getattr(response, "content", "")
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or ""))
            else:
                parts.append(str(item))
        return "".join(parts)
    return str(content or "")


class ContinuousCommandFilter:
    """Classify Whisper transcripts with the active MyDive LLM.

    Uses the user-selected provider/model with reasoning disabled first; if the
    provider rejects ``none`` it retries with ``minimal``.
    """

    def __init__(
        self,
        cfg: Config,
        *,
        criterion: str | None = None,
        llm: LLMClient | None = None,
        llm_factory: Callable[..., LLMClient] | None = None,
        log_fn: Callable[[str], None] | None = None,
    ) -> None:
        self.cfg = cfg
        criterion_value = criterion
        if criterion_value is None:
            criterion_value = cfg.get("audio.continuous.filter_criterion", "")
        self.criterion = str(criterion_value or "").strip() or DEFAULT_CONTINUOUS_FILTER_CRITERION
        self._llm = llm
        self._injected_llm = llm is not None
        self._llm_factory = llm_factory or create_llm
        self._effort = "none"
        self._log = log_fn or (lambda message: print(message, file=sys.stderr, flush=True))

    def _create_llm(self, effort: str) -> LLMClient:
        try:
            return self._llm_factory(self.cfg, reasoning_effort=effort)
        except TypeError:
            # Custom/test factories may not accept the optional keyword.
            return self._llm_factory(self.cfg)

    def _ensure_llm(self) -> LLMClient:
        if self._llm is None:
            self._llm = self._create_llm(self._effort)
        return self._llm

    def _fallback_to_minimal(self) -> None:
        if self._injected_llm or self._effort == "minimal":
            return
        self._log("[continuous] reasoning_effort=none failed; retrying with minimal")
        old = self._llm
        self._llm = None
        self._effort = "minimal"
        close = getattr(old, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass

    def _complete(self, messages: list[dict[str, Any]]) -> LLMResponse:
        client = self._ensure_llm()
        try:
            return client.complete(messages, session_id="mydive-continuous-filter")
        except Exception:
            if self._effort == "none" and not self._injected_llm:
                self._fallback_to_minimal()
                client = self._ensure_llm()
                return client.complete(messages, session_id="mydive-continuous-filter")
            raise

    def classify(
        self,
        transcript: str,
        *,
        context: str = "",
    ) -> dict[str, Any]:
        text = " ".join(str(transcript or "").split()).strip()
        if not text:
            return {
                "decision": "ignore",
                "command": "",
                "clarify_question": "",
                "confidence": 0.0,
                "reason": "пустой текст",
            }
        user_text = f"Распознанный текст из комнаты (может содержать ошибки):\n{text}"
        if context.strip():
            user_text += (
                "\n\nУточнение:\n"
                + context.strip()
                + "\n\nУчти только этот уточняющий контекст: если ответ подтверждает или уточняет команду, "
                "верни command с итоговой командой; если всё ещё непонятно — clarify; если это не команда — ignore."
            )
        messages = [
            {"role": "system", "content": build_continuous_filter_prompt(self.criterion)},
            {"role": "user", "content": user_text},
        ]
        try:
            response = self._complete(messages)
            content = _response_text(response)
            return parse_filter_response(content, transcript=text)
        except Exception as exc:  # noqa: BLE001 - filter failures must not execute anything
            self._log(f"[continuous] filter LLM error: {type(exc).__name__}: {exc}")
            return {
                "decision": "ignore",
                "command": "",
                "clarify_question": "",
                "confidence": 0.0,
                "reason": f"Ошибка LLM: {type(exc).__name__}: {exc}",
                "error": True,
            }
