import io
import sys
import types
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from mydive.agent import Agent
from mydive.llm.base import LLMClient, LLMResponse, ToolCall
from mydive.memory import MemoryStore
from mydive.tools.base import ToolRegistry
from mydive.tools.memory import MemoryTool
from mydive.tools.settings import SettingsTool


def _wav_bytes(seconds: float = 0.05, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(np.zeros(int(rate * seconds), dtype="<i2").tobytes())
    return buf.getvalue()


# --- memory store / tool -----------------------------------------------

def test_memory_store_operations(tmp_path: Path):
    store = MemoryStore(tmp_path / ".mydive" / "memory.md")
    assert store.load() == [] and store.as_prompt() == ""
    assert store.save("Пользователя зовут Павел") == 1
    assert store.save("Говорить от имени женского персонажа") == 2
    assert store.save("  Пользователя   зовут Павел ") == 1  # duplicate normalized
    assert store.load() == ["Пользователя зовут Павел", "Говорить от имени женского персонажа"]
    prompt = store.as_prompt()
    assert "Saved memory" in prompt and "Павел" in prompt and "женского" in prompt
    removed = store.delete(index=1)
    assert removed == "Пользователя зовут Павел"
    assert store.load() == ["Говорить от имени женского персонажа"]
    removed2 = store.delete(content="женского")
    assert "женского" in removed2 and store.load() == []
    with pytest.raises(ValueError):
        store.delete(index=1)
    with pytest.raises(ValueError):
        store.save("   ")
    store.save("a b c")
    assert store.clear() == 1
    assert store.load() == []


def test_memory_tool_actions(tmp_path: Path):
    tool = MemoryTool({"_root": str(tmp_path)})
    assert "empty" in tool.run(action="list").text.lower()
    r = tool.run(action="save", content="Имя пользователя: Павел")
    assert "Saved to persistent memory (#1)" in r.text
    tool.run(action="save", content="Отвечай как женский персонаж")
    listed = tool.run(action="list").text
    assert "1. Имя пользователя: Павел" in listed and "2. Отвечай как женский персонаж" in listed
    deleted = tool.run(action="delete", index=1).text
    assert "Павел" in deleted
    assert len(MemoryStore(tmp_path / ".mydive" / "memory.md").load()) == 1
    cleared = tool.run(action="clear").text
    assert "Cleared 1" in cleared
    with pytest.raises(ValueError):
        tool.run(action="save", content="")


class ScriptedLLM(LLMClient):
    def __init__(self, responses: list[LLMResponse]):
        self.responses = list(responses)
        self.calls: list[list[dict[str, Any]]] = []

    def complete(self, messages, tools=None, session_id=None):
        self.calls.append([dict(m) if not isinstance(m.get("content"), list) else m for m in messages])
        if not self.responses:
            return LLMResponse(content="ok")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_agent_injects_memory_and_updates_after_save(tmp_path: Path):
    store = MemoryStore(tmp_path / "memory.md")
    store.save("Пользователя зовут Павел")
    llm = ScriptedLLM([LLMResponse(content="Привет, Павел!"), LLMResponse(content="Запомнила."), LLMResponse(content="Хорошо.")])
    registry = ToolRegistry()
    memory_tool = MemoryTool({"_root": str(tmp_path), "path": "memory.md"})
    registry.register(memory_tool)
    agent = Agent(llm, registry, memory_store=store)
    initial_system = agent.messages[0]["content"]
    assert "Пользователя зовут Павел" in initial_system
    assert agent.run("Привет") == "Привет, Павел!"
    # Save new preference via tool and verify it is injected on the next LLM step
    # as an append-only context update (the cached system prefix stays byte-identical).
    llm.responses = [
        LLMResponse(tool_calls=[ToolCall(id="m1", name="memory", arguments={"action": "save", "content": "Говори от имени женского персонажа"})]),
        LLMResponse(content="Запомнила."),
    ]
    assert agent.run("Говори от имени женского персонажа") == "Запомнила."
    last_call = llm.calls[-1]
    assert last_call[0]["content"] == initial_system
    assert "Пользователя зовут Павел" in last_call[0]["content"]
    appended = "\n".join(str(m.get("content") or "") for m in last_call[1:])
    assert "Говори от имени женского персонажа" in appended
    assert "Saved memory added/updated" in appended


# --- context fill / compaction -----------------------------------------

def test_context_usage_callback_and_estimation(tmp_path: Path):
    infos: list[dict[str, Any]] = []
    llm = ScriptedLLM([LLMResponse(content="ok")])
    agent = Agent(llm, ToolRegistry(), memory_store=None, context_window_tokens=5000, on_context=infos.append)
    assert infos and infos[0]["limit_tokens"] == 5000 and 0 <= infos[0]["ratio"] < 1
    agent.run("hello")
    assert infos[-1]["used_tokens"] > infos[0]["used_tokens"]
    usage = agent.context_usage()
    assert usage["limit_tokens"] == 5000 and usage["used_tokens"] >= infos[-1]["used_tokens"] - 1


def test_context_compaction_summarizes_and_reinjects_memory(tmp_path: Path):
    store = MemoryStore(tmp_path / "memory.md")
    store.save("Пользователя зовут Павел")
    store.save("Персона: женский персонаж, используй женские окончания")

    llm = ScriptedLLM([])
    compactions: list[str] = []
    contexts: list[dict[str, Any]] = []
    agent = Agent(
        llm,
        ToolRegistry(),
        memory_store=store,
        context_window_tokens=10000,
        compact_at_ratio=0.5,
        compact_keep_turns=2,
        on_context=contexts.append,
        on_compaction=compactions.append,
    )
    old_text = "старая информация подробности " * 150
    agent.messages = [
        agent.messages[0],
        {"role": "user", "content": "old question " + old_text},
        {"role": "assistant", "content": "old answer " + old_text},
        {"role": "user", "content": "recent question"},
    ]
    # The active task is answered first; compaction runs afterwards only when idle.
    llm.responses = [
        LLMResponse(content="Ответ на недавний вопрос."),
        LLMResponse(content="- User is Pavel; persona: female character"),
    ]
    answer = agent.run("recent follow-up")
    assert answer == "Ответ на недавний вопрос."
    assert "Compress the conversation above" not in str(llm.calls[0][-1].get("content") or "")
    assert agent.wait_for_idle_compaction(5.0)
    assert compactions and "Context compacted" in compactions[0]
    assert len(llm.calls) == 2
    summary_call = llm.calls[1]
    assert any("old question" in str(m.get("content") or "") for m in summary_call)
    assert "Compress the conversation above" in str(summary_call[-1].get("content") or "")
    system_prompt = agent.messages[0]["content"]
    assert "Pavel" in system_prompt  # summary
    assert "Пользователя зовут Павел" in system_prompt  # memory re-injected
    assert "женские окончания" in system_prompt
    # Old turns are gone, recent turn is kept.
    rest = agent.messages[1:]
    assert rest[0]["role"] == "user" and "recent question" in rest[0]["content"]
    assert not any("old question" in str(m.get("content")) for m in rest)
    assert agent.last_context_tokens < 3500
    assert contexts[-1]["ratio"] < 0.6


def test_context_compaction_survives_summary_failure(tmp_path: Path):
    class FailingSummaryLLM(LLMClient):
        def __init__(self):
            self.n = 0

        def complete(self, messages, tools=None, session_id=None):
            self.n += 1
            if self.n == 2:
                raise RuntimeError("summary backend down")
            return LLMResponse(content="Recovered answer")

    agent = Agent(
        FailingSummaryLLM(),
        ToolRegistry(),
        context_window_tokens=300,
        compact_at_ratio=0.5,
        compact_keep_turns=1,
    )
    agent.messages = [
        agent.messages[0],
        {"role": "user", "content": "old " * 200},
        {"role": "assistant", "content": "old answer " * 100},
        {"role": "user", "content": "new question"},
    ]
    assert agent.run("new question") == "Recovered answer"
    assert agent.wait_for_idle_compaction(5.0)
    assert "Automatic summary unavailable" in agent._compacted_summary
    assert agent.messages[1]["content"] == "new question"


def test_hard_context_limit_pauses_compacts_and_continues_mid_task():
    from mydive.tools.base import Tool, ToolResult

    class BigTool(Tool):
        name = "big"
        description = "Return a large result"
        parameters = {"type": "object", "properties": {}}

        def run(self, **kwargs: Any) -> ToolResult:
            return ToolResult(text="x" * 23000)

    class HardLimitLLM(LLMClient):
        def __init__(self):
            self.calls: list[list[dict]] = []
            self.saw_summary = 0

        def complete(self, messages, tools=None, session_id=None):
            snapshot = [dict(m) for m in messages]
            self.calls.append(snapshot)
            last_text = str(messages[-1].get("content") or "")
            if "Compress the conversation above" in last_text:
                self.saw_summary += 1
                return LLMResponse(content="- compacted task state with tool result")
            if "Continue the current task" in last_text:
                return LLMResponse(content="continued and finished")
            if not any(m.get("role") == "tool" for m in messages):
                return LLMResponse(
                    tool_calls=[ToolCall(id="big-1", name="big", arguments={})]
                )
            return LLMResponse(content="continued and finished")

    registry = ToolRegistry()
    registry.register(BigTool())
    llm = HardLimitLLM()
    compactions: list[str] = []
    agent = Agent(
        llm,
        registry,
        context_window_tokens=6000,
        compact_at_ratio=0.99,
        compact_keep_turns=1,
        on_compaction=compactions.append,
    )
    assert agent.run("do a big task") == "continued and finished"
    # Call 0 starts the task (tool call), call 1 is the synchronous mid-task
    # summary triggered at 95%, call 2 continues the same task after compaction.
    assert len(llm.calls) == 3 and llm.saw_summary == 1
    assert "Compress the conversation above" not in str(llm.calls[0][-1].get("content") or "")
    assert "Compress the conversation above" in str(llm.calls[1][-1].get("content") or "")
    assert llm.calls[1][-1]["role"] == "user"
    continuation = str(llm.calls[2][-1].get("content") or "")
    assert "Continue the current task" in continuation
    system = str(llm.calls[2][0].get("content") or "")
    assert "compacted task state with tool result" in system
    assert not any("x" * 1000 in str(m.get("content") or "") for m in agent.messages[1:])
    assert compactions and "Context compacted" in compactions[0]
    assert agent.last_context_tokens < int(6000 * 0.95)


def test_threshold_compaction_waits_until_active_task_finishes():
    from mydive.tools.base import Tool, ToolResult

    class EchoTool(Tool):
        name = "echo"
        description = "Echo text"
        parameters = {"type": "object", "properties": {"text": {"type": "string"}}}

        def run(self, **kwargs: Any) -> ToolResult:
            return ToolResult(text=str(kwargs.get("text", "")))

    class ToolThenSummaryLLM(LLMClient):
        def __init__(self):
            self.calls: list[str] = []

        def complete(self, messages, tools=None, session_id=None):
            last_text = str(messages[-1].get("content") or "")
            self.calls.append(last_text)
            if "Compress the conversation above" in last_text:
                return LLMResponse(content="- concise summary")
            if not any(m.get("role") == "tool" for m in messages):
                return LLMResponse(
                    tool_calls=[ToolCall(id="t1", name="echo", arguments={"text": "step"})]
                )
            return LLMResponse(content="finished")

    registry = ToolRegistry()
    registry.register(EchoTool())
    llm = ToolThenSummaryLLM()
    agent = Agent(
        llm,
        registry,
        context_window_tokens=1000,
        compact_at_ratio=0.3,
        compact_keep_turns=1,
    )
    # The system prompt alone is already above the threshold, so mid-task
    # compaction would have happened before the training step if not deferred.
    assert agent.run("do the task") == "finished"
    assert agent.wait_for_idle_compaction(5.0)
    assert len(llm.calls) == 3
    assert "Compress the conversation above" not in llm.calls[0]
    assert "Compress the conversation above" not in llm.calls[1]
    assert "Compress the conversation above" in llm.calls[2]
    assert agent._compacted_summary == "- concise summary"


def test_background_compaction_does_not_block_new_task_and_discards_stale_summary():
    import threading

    summary_started = threading.Event()
    release_summary = threading.Event()

    class SlowSummaryLLM(LLMClient):
        def __init__(self):
            self.lock = threading.Lock()
            self.summaries = 0

        def complete(self, messages, tools=None, session_id=None):
            last_text = str(messages[-1].get("content") or "")
            if "Compress the conversation above" in last_text:
                with self.lock:
                    self.summaries += 1
                    number = self.summaries
                if number == 1:
                    summary_started.set()
                    assert release_summary.wait(5.0)
                    return LLMResponse(content="- stale summary")
                return LLMResponse(content="- fresh summary")
            for message in reversed(messages):
                if message.get("role") == "user":
                    return LLMResponse(content="answer: " + str(message.get("content") or ""))
            return LLMResponse(content="ok")

    agent = Agent(
        SlowSummaryLLM(),
        ToolRegistry(),
        context_window_tokens=1000,
        compact_at_ratio=0.3,
        compact_keep_turns=1,
    )
    agent.messages += [
        {"role": "user", "content": "old question " + "old filler " * 300},
        {"role": "assistant", "content": "old answer"},
    ]
    assert agent.run("first task") == "answer: first task"
    assert summary_started.wait(5.0)
    # While the slow summary LLM call is running in the background, a new task
    # must start and finish immediately without waiting for compaction.
    outcomes: list[str] = []
    second = threading.Thread(target=lambda: outcomes.append(agent.run("second task")), daemon=True)
    second.start()
    second.join(timeout=3.0)
    assert not second.is_alive(), "new task was blocked by background compaction"
    assert outcomes == ["answer: second task"]
    release_summary.set()
    assert agent.wait_for_idle_compaction(5.0)
    # The stale summary built from the old conversation is discarded; a fresh
    # summary is produced once the agent is idle again.
    assert agent._compacted_summary == "- fresh summary"
    rest = [str(m.get("content") or "") for m in agent.messages[1:]]
    assert "second task" in rest and "answer: second task" in rest


def test_agent_adopt_session_preserves_history(tmp_path: Path):
    llm1 = ScriptedLLM([LLMResponse(content="Первый ответ")])
    a1 = Agent(llm1, ToolRegistry())
    a1.run("запомни контекст")
    a2 = Agent(ScriptedLLM([LLMResponse(content="Второй ответ")]), ToolRegistry())
    a2.adopt_session(a1)
    assert any(m.get("content") == "запомни контекст" for m in a2.messages[1:])
    assert any(m.get("content") == "Первый ответ" for m in a2.messages[1:])


# --- settings tool ------------------------------------------------------

def _temp_config(tmp_path: Path) -> Path:
    source = Path(__file__).resolve().parents[1] / "config.toml"
    target = tmp_path / "config.toml"
    target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    return target


def test_settings_tool_get_and_set(tmp_path: Path, monkeypatch):
    import os

    config_path = _temp_config(tmp_path)
    changed: list[list[str]] = []
    tool = SettingsTool({"_root": str(tmp_path), "_config_path": str(config_path), "_on_changed": changed.append})
    summary = tool.run(action="get").text
    assert "deepseek-v4.1-flash" in summary and "OPENCODE_API_KEY" not in summary
    result = tool.run(
        action="set",
        changes={
            "tts.voice": "bob",  # alias -> tts.macvox.voice while active provider is macvox
            "audio.silence_ms": "1500",
            "wake.phrase": "Джарвис",
            "tts.piper.voice": "ru_RU-dmitri-medium",
            "llm.compact_at_ratio": 0.8,
        },
    )
    assert "tts.macvox.voice = 'bob'" in result.text
    assert "wake.vosk.aliases = Джарвис" in result.text
    assert changed and changed[-1] == [
        "tts.macvox.voice",
        "audio.silence_ms",
        "wake.vosk.phrase",
        "tts.piper.voice",
        "llm.compact_at_ratio",
        "wake.vosk.aliases",
    ]
    from mydive.config import Config

    cfg = Config.load(config_path)
    assert cfg.get("tts.macvox.voice") == "bob"
    assert cfg.get("audio.silence_ms") == 1500
    assert cfg.get("wake.vosk.phrase") == "Джарвис"
    assert cfg.get("wake.vosk.aliases") == ["Джарвис"]
    assert cfg.get("tts.piper.voice") == "ru_RU-dmitri-medium"
    assert cfg.get("llm.compact_at_ratio") == pytest.approx(0.8)
    # Switch active TTS provider and verify alias resolution for voice.
    tool.run(action="set", path="tts.active", value="sapi")
    tool.run(action="set", path="tts.voice", value="Irina")
    cfg = Config.load(config_path)
    assert cfg.get("tts.sapi.voice") == "Irina"
    assert tool.run(action="get", path="tts.voice").text == "tts.sapi.voice = 'Irina'"


def test_settings_tool_validation(tmp_path: Path):
    config_path = _temp_config(tmp_path)
    tool = SettingsTool({"_root": str(tmp_path), "_config_path": str(config_path)})
    with pytest.raises(ValueError, match="unknown or read-only"):
        tool.run(action="set", path="llm.opencode.api_key_env", value="X")
    with pytest.raises(ValueError, match="invalid value"):
        tool.run(action="set", path="audio.silence_ms", value=50)
    with pytest.raises(ValueError, match="invalid value"):
        tool.run(action="set", path="tts.active", value="unknown")
    with pytest.raises(ValueError, match="invalid value"):
        tool.run(action="set", path="wake.aliases", value=123)
    with pytest.raises(ValueError):
        tool.run(action="set")
    # Boolean strings accepted.
    tool.run(action="set", path="voice.speak_replies", value="false")
    from mydive.config import Config

    assert Config.load(config_path).get("voice.speak_replies") is False
    tool.run(action="set", path="desktop.notifications", value="false")
    assert Config.load(config_path).get("desktop.notifications") is False
    tool.run(action="set", path="wake.model", value="models/vosk-model-ru-0.22")
    assert Config.load(config_path).get("wake.vosk.model_path") == "models/vosk-model-ru-0.22"
    assert 'model_path": "models/vosk-model-ru-0.22"' in tool.run(action="get").text

    # Changing only the phrase replaces the old phrase alias and keeps custom ones.
    tool.run(action="set", path="wake.aliases", value="компьютер, алиса")
    tool.run(action="set", path="wake.phrase", value="пятница")
    cfg = Config.load(config_path)
    assert cfg.get("wake.vosk.phrase") == "пятница"
    assert cfg.get("wake.vosk.aliases") == ["пятница", "алиса"]


# --- piper TTS ----------------------------------------------------------

def test_piper_tts_with_fake_piper_module(tmp_path: Path, monkeypatch):
    from mydive.tts.piper import PiperTTS

    model_dir = tmp_path / "models" / "piper"
    model_dir.mkdir(parents=True)
    (model_dir / "ru_RU-irina-medium.onnx").write_bytes(b"fake")
    (model_dir / "ru_RU-irina-medium.onnx.json").write_text("{}", encoding="utf-8")

    wav = _wav_bytes(0.05)
    created = {}

    class FakeSynthesisConfig:
        def __init__(self, **kwargs):
            created["config"] = kwargs

    class FakeVoice:
        @classmethod
        def load(cls, model_path, config_path=None, use_cuda=False):
            created["load"] = {"model_path": model_path, "config_path": config_path, "use_cuda": use_cuda}
            return cls()

        def synthesize_wav(self, text, wav_file, syn_config=None):
            created["text"] = text
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(16000)
            wav_file.writeframes(wav[44:])

    fake_mod = types.ModuleType("piper_tts")
    fake_mod.PiperVoice = FakeVoice
    fake_mod.SynthesisConfig = FakeSynthesisConfig
    monkeypatch.setitem(sys.modules, "piper_tts", fake_mod)
    tool = PiperTTS({"_root": str(tmp_path), "voice": "ru_RU-irina-medium", "model_dir": "models/piper", "device": "cpu", "length_scale": 0.9})
    result = tool.synthesize("Привет")
    assert result[:4] == b"RIFF" and len(result) > 100
    assert created["text"] == "Привет"
    assert created["load"]["model_path"].endswith("ru_RU-irina-medium.onnx")
    assert created["load"]["use_cuda"] is False
    assert created["config"]["length_scale"] == pytest.approx(0.9)
    # Voice is cached on the second call.
    load_calls = created["load"]
    tool.synthesize("Ещё раз")
    assert created["load"] == load_calls

    missing = PiperTTS({"_root": str(tmp_path), "voice": "ru_RU-missing-medium", "model_dir": "models/piper"})
    with pytest.raises(RuntimeError, match="download-models piper"):
        missing.synthesize("Привет")


def test_tts_factory_piper(tmp_path: Path):
    from mydive.config import Config
    from mydive.tts import create_tts
    from mydive.tts.piper import PiperTTS

    cfg = Config({"tts": {"active": "piper", "piper": {"voice": "ru_RU-irina-medium", "model_dir": "models/piper"}}}, tmp_path)
    assert isinstance(create_tts(cfg), PiperTTS)



def test_memory_and_skills_merge_duplicates_on_save(tmp_path: Path):
    from mydive.memory import SkillStore

    memory = MemoryStore(tmp_path / "memory.md")
    memory.save("Always use the dark theme for all applications on this computer")
    merged_index = memory.save("Always use the dark theme for all applications on this computer please")
    assert merged_index == 1
    items = memory.load()
    assert len(items) == 1 and items[0].endswith("please")
    # Saving a shorter duplicate does not overwrite the more complete wording.
    assert memory.save("Always use the dark theme for all applications on this computer") == 1
    assert memory.load() == items
    replaced = memory.replace([items[0], items[0], "User lives in Tallinn"])
    assert replaced == [items[0], "User lives in Tallinn"]

    skills = SkillStore(tmp_path / "skills.md")
    skills.save("Check the screenshot scale before clicking.")
    skills.save("Check the screenshot scale before clicking carefully.")
    loaded = skills.load()
    assert len(loaded) == 1 and loaded[0].endswith("carefully.")
