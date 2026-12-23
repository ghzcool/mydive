"""Memory pages: situational memory stored outside the main prompt memory."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from mydive.agent import Agent, MAIN_SESSION_TOOLS
from mydive.app import build_agent
from mydive.config import Config
from mydive.llm.base import LLMClient, LLMResponse, ToolCall
from mydive.memory import MemoryStore, entry_id
from mydive.memory_pages import MemoryPageStore, split_entries
from mydive.tools.base import ToolRegistry
from mydive.tools.memory import MemoryTool
from mydive.tools.pages import DEFAULT_LLM_SESSION_ID, PagesTool


BIG_ENTRIES = [
    "Project Phoenix deployment checklist: build artifact, run smoke tests, verify database migrations and rollback plan in staging.",
    "Project Phoenix architecture notes: API gateway routes requests to billing service, memory store caches session tokens for 15 minutes.",
    "Project Phoenix incident runbook: if queue lag exceeds 500 messages, scale workers to 12, drain dead-letter queue, notify on-call lead.",
]
BIG_CONTENT = "\n".join(f"- {item}" for item in BIG_ENTRIES)


class ScriptedLLM(LLMClient):
    def __init__(self, responses: list[LLMResponse] | None = None):
        self.responses = list(responses or [])
        self.calls: list[list[dict[str, Any]]] = []
        self.tools: list[Any] = []
        self.sessions: list[str | None] = []

    def complete(self, messages, tools=None, session_id=None):
        self.calls.append([dict(m) if not isinstance(m.get("content"), list) else m for m in messages])
        self.tools.append(tools)
        self.sessions.append(session_id)
        if not self.responses:
            return LLMResponse(content="ok")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _stores(tmp_path: Path) -> tuple[MemoryStore, MemoryPageStore]:
    memory = MemoryStore(tmp_path / ".mydive" / "memory.md")
    pages = MemoryPageStore(tmp_path / ".mydive" / "memory_pages", memory_store=memory)
    return memory, pages


def test_page_store_crud_index_is_content_free_and_allows_small_pages(tmp_path: Path):
    memory, pages = _stores(tmp_path)
    memory.save("User lives in Tallinn")
    assert pages.list_pages() == []
    assert pages.as_prompt() == ""

    # Tiny pages are allowed: a single situational fact can live in its own page.
    tiny = pages.save_page(title="Tiny", description="Coffee preference", content="short fact")
    assert tiny["id"] == "tiny" and tiny["entries"] == 1 and tiny["chars"] < 160
    assert "short fact" not in pages.as_prompt()
    pages.delete_page("tiny")
    with pytest.raises(ValueError, match="title is required"):
        pages.save_page(description="missing title", content=BIG_CONTENT)
    with pytest.raises(ValueError, match="description is required"):
        pages.save_page(title="Phoenix", content=BIG_CONTENT)

    saved = pages.save_page(title="Phoenix", description="Deployment and incident notes", content=BIG_CONTENT)
    assert saved["id"] == "phoenix"
    assert saved["entries"] == 3
    assert saved["chars"] == sum(len(item) for item in BIG_ENTRIES)
    assert (tmp_path / ".mydive" / "memory_pages" / "phoenix.md").is_file()
    assert (tmp_path / ".mydive" / "memory_pages" / "index.json").is_file()

    listed = pages.list_pages()
    assert len(listed) == 1
    assert listed[0]["title"] == "Phoenix"
    assert listed[0]["entries"] == 3
    assert "content" not in listed[0]
    # The prompt/index contains titles and descriptions only, never page content.
    prompt = pages.as_prompt()
    assert "Phoenix" in prompt and "Deployment and incident notes" in prompt
    assert "Project Phoenix deployment checklist" not in prompt
    assert "Project Phoenix deployment checklist" not in "\n".join(pages.index_entries())

    full = pages.read_page("phoenix")
    assert "Project Phoenix architecture notes" in full["content"]
    assert full["entries"] == 3
    # Reading by exact title also resolves the page.
    assert pages.read_page("Phoenix")["id"] == "phoenix"

    # Updating a page does not create a duplicate entry or a new page.
    updated = pages.save_page(
        page="phoenix",
        title="Phoenix project",
        description="Deployment, architecture and incident notes",
        content=BIG_CONTENT + "\nProject Phoenix monitoring dashboard is Grafana at port 3000.",
    )
    assert updated["entries"] == 4
    assert len(pages.list_pages()) == 1
    assert "Grafana" in pages.read_page("phoenix")["content"]

    appended = pages.append_page("phoenix", "- Rotation policy: rotate API keys every 90 days.")
    assert appended["entries"] == 5
    assert "rotate API keys" in pages.read_page("phoenix")["content"]

    deleted = pages.delete_page("phoenix")
    assert deleted["deleted"] == "phoenix"
    assert pages.list_pages() == []
    assert not (tmp_path / ".mydive" / "memory_pages" / "phoenix.md").exists()


def test_page_store_recovers_markdown_files_without_index(tmp_path: Path):
    directory = tmp_path / "pages"
    directory.mkdir()
    (directory / "orphan.md").write_text("# Memory page: Orphan notes\n\n- first fact\n- second fact\n", encoding="utf-8")
    pages = MemoryPageStore(directory)
    listed = pages.list_pages()
    assert len(listed) == 1
    assert listed[0]["id"] == "orphan"
    assert listed[0]["title"] == "Orphan notes"
    assert pages.read_page("orphan")["content"] == "first fact\nsecond fact"


def test_move_from_memory_ids_and_indices_removes_from_main(tmp_path: Path):
    memory, pages = _stores(tmp_path)
    memory.save("User lives in Tallinn")
    group = [
        "Home server hostname is atlas-node-01 and its IP address is 10.20.30.40 on the local LAN.",
        "Home server backup schedule: snapshots run every Sunday at 02:30 to the external NAS volume.",
        "Home server DNS records are managed by Pi-hole at 10.20.30.2 with local overrides for atlas.lan.",
    ]
    for item in group:
        memory.save(item)

    by_id = pages.move_from_memory(
        page="home-server",
        title="Home server",
        description="Home server addresses, backups and DNS",
        ids=[entry_id(group[0])],
        contents=["backup schedule"],
        indices=[4],
    )
    assert by_id["entries"] == 3
    assert by_id["removed_from_main"] == 3
    assert memory.load() == ["User lives in Tallinn"]
    content = pages.read_page("home-server")["content"]
    for item in group:
        assert item in content
    assert "Tallinn" not in pages.as_prompt()

    # Explicit removal from pages is used when main memory wins a duplicate.
    removed = pages.remove_entries_from_pages([group[0]])
    assert removed["removed_entries"] == 1
    assert group[0] not in pages.read_page("home-server")["content"]
    assert group[1] in pages.read_page("home-server")["content"]

    # Moving a single short fact can create a tiny page.
    memory.save("Bike lock code is 4821")
    tiny = pages.move_from_memory(
        page="bike",
        title="Bike",
        description="Bike lock info",
        contents=["4821"],
    )
    assert tiny["entries"] == 1 and tiny["chars"] < 160
    assert "Bike lock code is 4821" not in memory.load()
    assert "Bike lock code is 4821" in pages.read_page("bike")["content"]


def test_move_between_pages_and_memory_tool_dedups_pages(tmp_path: Path):
    memory, pages = _stores(tmp_path)
    pages.save_page(title="Phoenix", description="Phoenix project notes", content=BIG_CONTENT)
    pages.save_page(
        title="Other",
        description="Other large thematic notes",
        content=(
            "Other theme alpha details: workflow steps, review checkpoints and reporting cadence for weekly ops.\n"
            "Other theme beta details: contact escalation matrix, maintenance windows and archive retention rules."
        ),
    )
    moved = pages.move_from_page(
        "phoenix",
        "other",
        indices=[1],
    )
    assert moved["source_page"] == "phoenix"
    assert moved["source_remaining"] == 2
    assert "Project Phoenix deployment checklist" in pages.read_page("other")["content"]
    assert "Project Phoenix deployment checklist" not in pages.read_page("phoenix")["content"]

    # Main MemoryTool save removes a matching fact from a page.
    memory_tool = MemoryTool(
        {
            "_root": str(tmp_path),
            "path": str(tmp_path / ".mydive" / "memory.md"),
            "_pages_dir": str(tmp_path / ".mydive" / "memory_pages"),
        }
    )
    res = memory_tool.run(action="save", content="Project Phoenix monitoring dashboard is Grafana at port 3000.")
    assert "Saved to persistent memory" in res.text
    # Put the exact page fact into main memory via MemoryTool.
    res = memory_tool.run(action="save", content=BIG_ENTRIES[1])
    assert "Saved to persistent memory" in res.text
    # MemoryTool created its own MemoryStore; it shares the pages folder.
    assert BIG_ENTRIES[1] not in pages.read_page("phoenix")["content"]
    assert BIG_ENTRIES[1] in memory.load() or BIG_ENTRIES[1] in MemoryStore(tmp_path / ".mydive" / "memory.md").load()


def test_pages_tool_actions_and_compact_schemas(tmp_path: Path):
    memory_path = tmp_path / ".mydive" / "memory.md"
    pages_dir = tmp_path / ".mydive" / "memory_pages"
    tool = PagesTool({"_memory_path": str(memory_path), "_pages_dir": str(pages_dir)})
    memory_tool = MemoryTool(
        {"_root": str(tmp_path), "path": str(memory_path), "_pages_dir": str(pages_dir)}
    )
    schema_text = json.dumps(tool.schema(), ensure_ascii=False)
    assert "Situational/topic-specific memory pages" in schema_text
    assert "read loads one page fully" in schema_text
    assert "tiny pages are allowed" in schema_text
    assert "min ~160" not in schema_text

    memory_tool.run(action="save", content="User prefers concise answers")
    for item in BIG_ENTRIES[:2]:
        memory_tool.run(action="save", content=item)
    assert "Memory pages: none" in tool.run(action="list").text

    tiny = json.loads(
        tool.run(action="save", title="Tiny", description="tiny page", content="just one short line").text
    )
    assert tiny["saved"]["entries"] == 1 and tiny["saved"]["chars"] < 160
    tool.run(action="delete", page="tiny")
    created = json.loads(tool.run(action="save", page="phoenix", title="Phoenix", description="Project notes", content=BIG_CONTENT).text)
    assert created["saved"]["id"] == "phoenix"
    # Saving the page removed matching facts from main memory.
    main_items = MemoryStore(memory_path).load()
    assert main_items == ["User prefers concise answers"]

    listed = tool.run(action="list").text
    assert "phoenix" in listed and "Project notes" in listed
    assert "Project Phoenix deployment checklist" not in listed
    assert "No memory pages match" in tool.run(action="search", query="missing").text
    assert "phoenix" in tool.run(action="search", query="Project notes").text

    read = tool.run(action="read", page="phoenix").text
    assert "Project Phoenix deployment checklist" in read
    assert "Facts: 3" in read

    appended = json.loads(tool.run(action="append", page="phoenix", content="Phoenix extra: deploy on Fridays at 10:00 UTC.").text)
    assert appended["appended"]["entries"] == 4

    # Main memory duplicate save removes the matching entry from the page.
    memory_tool.run(action="save", content="Phoenix extra: deploy on Fridays at 10:00 UTC.")
    assert "Phoenix extra" not in tool.run(action="read", page="phoenix").text

    # Move a main-memory fact into the page by id.
    main_items = MemoryStore(memory_path).load()
    target_item = next(item for item in main_items if "concise answers" in item)
    moved = json.loads(tool.run(action="move", page="phoenix", ids=[entry_id(target_item)]).text)
    assert moved["moved"]["entries"] == 4
    assert target_item not in MemoryStore(memory_path).load()
    assert target_item in tool.run(action="read", page="phoenix").text

    deleted = json.loads(tool.run(action="delete", page="phoenix").text)
    assert deleted["deleted"] == "phoenix"
    assert "Memory pages: none" in tool.run(action="list").text


def test_defragment_deterministic_merges_and_keeps_small_pages(tmp_path: Path):
    memory, pages = _stores(tmp_path)
    pages.save_page(
        title="Phoenix",
        description="Phoenix notes",
        content=BIG_CONTENT,
        remove_from_main=False,
    )
    memory.path.write_text(
        "# MyDive persistent memory\n\n- User name is Pavel\n- User name is Pavel\n"
        f"- {BIG_ENTRIES[0]}\n- Tiny leftover fact about coffee preference: espresso after lunch.\n",
        encoding="utf-8",
    )

    result = pages.defragment_deterministic()
    assert result["mode"] == "deterministic"
    assert result["removed_from_main"] >= 2
    assert result["pages"] and result["pages"][0]["id"] == "phoenix"
    main_items = memory.load()
    assert main_items.count("User name is Pavel") == 1
    assert BIG_ENTRIES[0] not in main_items  # page wins for duplicates
    page_content = pages.read_page("phoenix")["content"]
    assert BIG_ENTRIES[0] in page_content
    assert BIG_ENTRIES[1] in page_content and BIG_ENTRIES[2] in page_content

    # A page whose facts are below the old minimum stays a page (tiny pages are allowed).
    memory2, pages2 = _stores(tmp_path / "second")
    small_facts = [
        "Garage code note: stored in hallway drawer.",
        "Garage door remote is in the car.",
    ]
    pages2._write_page_entries(
        {"id": "small", "title": "Small", "description": "small", "file": "small.md", "created_at": "", "updated_at": ""},
        small_facts,
        remove_from_main=False,
    )
    pages2._save_index(
        [{"id": "small", "title": "Small", "description": "small", "file": "small.md", "created_at": "", "updated_at": "", "entries": 2, "chars": 80}]
    )
    assert pages2.list_pages()
    result2 = pages2.defragment_deterministic()
    assert [page["id"] for page in pages2.list_pages()] == ["small"]
    assert result2["removed_pages"] == 0
    assert "released_to_memory" not in result2
    assert "Garage code" in pages2.read_page("small")["content"]
    assert "Garage door remote" in pages2.read_page("small")["content"]
    assert not any("Garage code" in item for item in memory2.load())
    assert not any("Garage door remote" in item for item in memory2.load())


def test_defragment_llm_compresses_without_loss_and_falls_back(tmp_path: Path):
    memory_path = tmp_path / ".mydive" / "memory.md"
    pages_dir = tmp_path / ".mydive" / "memory_pages"
    memory = MemoryStore(memory_path)
    memory.save("User name is Pavel")
    pages = MemoryPageStore(pages_dir, memory_store=memory)
    pages.save_page(title="Phoenix", description="Phoenix notes", content=BIG_CONTENT)
    payload = {
        "memory": ["User name is Pavel", "User prefers concise answers"],
        "pages": [
            {
                "id": "phoenix",
                "title": "Phoenix",
                "description": "Phoenix project operations",
                "entries": BIG_ENTRIES,
            },
            {
                "id": "trip",
                "title": "Trip",
                "description": "Small trip notes",
                "entries": ["Passport expires in May 2028."],
            },
        ],
    }
    llm = ScriptedLLM([LLMResponse(content="```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```")])

    tool = PagesTool(
        {
            "_memory_path": str(memory_path),
            "_pages_dir": str(pages_dir),
            "_llm_factory": lambda cfg: llm,
        }
    )
    result = json.loads(tool.run(action="defragment", summarize=True).text)
    assert result["defragmented"]["mode"] == "llm"
    # OpenCode requires x-opencode-session on every request (including utility calls).
    assert llm.sessions == [DEFAULT_LLM_SESSION_ID]
    assert memory.load() == ["User name is Pavel", "User prefers concise answers"]
    full = pages.read_page("phoenix")
    assert full["description"] == "Phoenix project operations"
    for entry in BIG_ENTRIES:
        assert entry in full["content"]
    # Small pages from LLM defragmentation are preserved instead of being dumped into main memory.
    assert pages.read_page("trip")["content"] == "Passport expires in May 2028."
    assert "Passport expires in May 2028." not in memory.load()

    # Broken LLM JSON falls back to safe deterministic defragmentation.
    bad_llm = ScriptedLLM([LLMResponse(content="not json at all")])
    tool._llm_factory = lambda cfg: bad_llm
    fallback = json.loads(tool.run(action="defragment", summarize=True).text)
    assert fallback["defragmented"]["mode"] == "deterministic"
    assert "llm_error" in fallback["defragmented"]
    assert bad_llm.sessions == [DEFAULT_LLM_SESSION_ID]


def test_agent_injects_memory_and_page_index_without_content_and_appends_deltas(tmp_path: Path):
    memory, pages = _stores(tmp_path)
    memory.save("User name is Pavel")
    pages.save_page(title="Phoenix", description="Deployment and incident notes", content=BIG_CONTENT)

    llm = ScriptedLLM(
        [
            LLMResponse(content="hello"),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="p1",
                        name="pages",
                        arguments={
                            "action": "save",
                            "page": "recipes",
                            "title": "Recipes",
                            "description": "Favorite cooking recipes",
                            "content": (
                                "Recipe one: pancake batter uses two eggs, two hundred milliliters of milk and one hundred grams of flour.\n"
                                "Recipe two: tomato soup needs onion, garlic, canned tomatoes, basil, vegetable stock and olive oil."
                            ),
                        },
                    )
                ]
            ),
            LLMResponse(content="stored"),
        ]
    )
    registry = ToolRegistry()
    registry.register(PagesTool({"_memory_path": str(memory.path), "_pages_dir": str(pages.directory)}))
    agent = Agent(llm, registry, memory_store=memory, pages_store=pages)
    system = agent.messages[0]["content"]
    assert "User name is Pavel" in system
    assert "## Memory pages" in system
    assert "Phoenix" in system and "Deployment and incident notes" in system
    assert "Project Phoenix deployment checklist" not in system  # content NOT in prompt
    initial_system = system

    assert agent.run("hi") == "hello"
    assert agent.run("remember recipes") == "stored"
    # Cache prefix stays byte-identical; the page metadata change arrives as a delta update.
    last_call = llm.calls[-1]
    assert last_call[0]["content"] == initial_system
    updates = "\n".join(str(m.get("content") or "") for m in last_call[1:])
    assert "Memory pages added/updated" in updates
    assert "Recipes" in updates and "Favorite cooking recipes" in updates
    assert "pancake batter" not in updates  # only metadata, never page content
    assert "User name is Pavel" not in updates  # unchanged memory not repeated

    # A later page description change also appears as an append-only delta.
    pages.save_page(page="phoenix", description="Updated Phoenix description")
    llm.responses = [LLMResponse(content="again")]
    assert agent.run("again") == "again"
    final_call = llm.calls[-1]
    assert final_call[0]["content"] == initial_system
    delta = "\n".join(str(m.get("content") or "") for m in final_call[1:])
    assert "Updated Phoenix description" in delta


def test_agent_session_persists_and_adopts_page_context_state(tmp_path: Path):
    memory, pages = _stores(tmp_path)
    memory.save("User name is Pavel")
    pages.save_page(title="Phoenix", description="Deployment notes", content=BIG_CONTENT)
    session = tmp_path / "session.json"
    agent = Agent(ScriptedLLM([LLMResponse(content="ok")]), ToolRegistry(), memory_store=memory, pages_store=pages, session_path=session)
    assert agent._context_pages_items and "Phoenix" in agent._context_pages_items[0]
    assert agent.run("hello") == "ok"

    restored = Agent(ScriptedLLM(), ToolRegistry(), memory_store=memory, pages_store=pages, session_path=session)
    assert restored.messages[0]["content"] == agent.messages[0]["content"]
    assert restored._context_pages_items == agent._context_pages_items

    adopted = Agent(ScriptedLLM(), ToolRegistry(), memory_store=memory, pages_store=pages)
    adopted.adopt_session(agent)
    assert adopted._context_pages_items == agent._context_pages_items
    assert "Phoenix" in adopted.messages[0]["content"]


def test_compaction_does_not_duplicate_memory_or_tools_and_reinjects_page_index(tmp_path: Path):
    memory, pages = _stores(tmp_path)
    memory.save("User name is Pavel")
    pages.save_page(title="Phoenix", description="Deployment and incident notes", content=BIG_CONTENT)
    llm = ScriptedLLM([])
    agent = Agent(
        llm,
        ToolRegistry(),
        memory_store=memory,
        pages_store=pages,
        context_window_tokens=40000,
        compact_at_ratio=0.05,
        compact_keep_turns=1,
    )
    filler = "older conversation detail " * 120
    agent.messages = [
        agent.messages[0],
        {"role": "user", "content": "old task " + filler},
        {"role": "assistant", "content": "old result " + filler},
        {"role": "user", "content": "recent task"},
    ]
    llm.responses = [
        LLMResponse(content="done"),
        LLMResponse(content="- Current task: recent task done; no open questions"),
    ]
    assert agent.run("follow-up") == "done"
    assert agent.wait_for_idle_compaction(5.0)
    summary_call = llm.calls[-1]
    instruction = str(summary_call[-1].get("content") or "")
    assert "Compress the conversation above" in instruction
    assert "Do NOT repeat entries already listed in Saved memory" in instruction
    assert "Memory pages index" in instruction
    assert "tool descriptions" in instruction
    assert "bullet points" in instruction
    # The cached prefix passed to the summarizer already contains memory + page metadata.
    assert "User name is Pavel" in str(summary_call[0].get("content") or "")
    assert "Phoenix" in str(summary_call[0].get("content") or "")
    # After compaction the live system prompt still has memory and the page index, not page content.
    system = agent.messages[0]["content"]
    assert "User name is Pavel" in system
    assert "Deployment and incident notes" in system
    assert "Project Phoenix deployment checklist" not in system
    assert "Earlier conversation summary (compacted)" in system
    assert "no open questions" in system


def test_memory_saving_guides_permanent_vs_situational_choice_and_pages_tool(tmp_path: Path):
    from mydive.agent import default_system_prompt, main_session_tool_prompt
    from mydive.tools.memory import MemoryTool
    from mydive.tools.pages import PagesTool

    memory_tool = MemoryTool({"_root": str(tmp_path)})
    pages_tool = PagesTool({"_memory_path": str(tmp_path / ".mydive" / "memory.md"), "_pages_dir": str(tmp_path / ".mydive" / "memory_pages")})
    memory_text = json.dumps(memory_tool.schema(), ensure_ascii=False)
    pages_text = json.dumps(pages_tool.schema(), ensure_ascii=False)
    assert "decide where it belongs" in memory_text
    assert "permanent/always-needed facts" in memory_text
    assert "situational or topic-specific facts" in memory_text
    assert "appropriate memory page" in memory_text
    assert "When saving memory" in pages_text and "create one as needed" in pages_text
    assert "tiny pages are allowed" in pages_text
    default = default_system_prompt()
    assert "Memory choice" in default and "Situational or topic-specific facts" in default
    assert "create a page with a short purpose-descriptive title and description" in default
    assert "situational/topic-specific facts" in main_session_tool_prompt()


def test_build_agent_wires_pages_tool_and_page_index(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("mydive.app.create_llm", lambda cfg: ScriptedLLM())
    cfg = Config(
        {
            "llm": {"max_steps": 10},
            "images": {"enabled": True},
            "sync": {"on_startup": False, "on_change": False},
        },
        tmp_path,
    )
    memory = MemoryStore(tmp_path / ".mydive" / "memory.md")
    memory.save("User name is Pavel")
    pages = MemoryPageStore(tmp_path / ".mydive" / "memory_pages", memory_store=memory)
    pages.save_page(title="Phoenix", description="Deployment and incident notes", content=BIG_CONTENT)

    agent = build_agent(cfg, llm=ScriptedLLM(), persist_session=False)
    try:
        assert "pages" in MAIN_SESSION_TOOLS
        assert "pages" in agent.registry.names()
        system = agent.messages[0]["content"]
        assert "User name is Pavel" in system
        assert "Phoenix" in system and "Deployment and incident notes" in system
        assert "Project Phoenix architecture notes" not in system
        registry_tool = agent.registry.get("pages")
        assert registry_tool is not None and registry_tool.store.directory == pages.directory
    finally:
        agent.close()
