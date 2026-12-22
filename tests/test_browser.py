import tempfile
from pathlib import Path
from typing import Any

import pytest

from mydive.tools.browser import BrowserTool


class FakeLocator:
    def __init__(self, page, selector=None):
        self.page = page
        self.selector = selector or ""
        self._exists = True
        self.attrs: dict[str, Any] = {"aria-pressed": None, "aria-label": ""}
        self.clicks = 0
        self.filled = None
        self.enter_pressed = False

    def count(self) -> int:
        return 1 if self._exists else 0

    @property
    def first(self):
        return self

    def get_attribute(self, name: str):
        return self.attrs.get(name)

    def click(self, timeout=None):
        self.clicks += 1
        self.page.clicks.append(self.selector)
        if self.page.after_click_attrs:
            self.attrs.update(self.page.after_click_attrs)

    def fill(self, value, timeout=None):
        self.filled = value
        self.attrs["filled"] = value

    def press(self, key):
        if key == "Enter":
            self.enter_pressed = True


class FakeKeyboard:
    def __init__(self, page):
        self.page = page

    def press(self, key):
        self.page.keys_pressed.append(key)


class FakePage:
    def __init__(self):
        self.url = "about:blank"
        self._title = "Test Page"
        self.goto_calls: list[tuple[str, Any]] = []
        self.evaluated = []
        self.evaluate_result: Any = []
        self.closed = False
        self.locators: dict[str, FakeLocator] = {}
        self.consent_clicked = False
        self.clicks: list[str] = []
        self.after_click_attrs: dict[str, Any] = {}
        self.keys_pressed: list[str] = []
        self.keyboard = FakeKeyboard(self)
        self.text_content = "Hello page text"
        self.wait_calls = []
        self.screenshot_data = b"\xff\xd8\xffshot"

    def is_closed(self):
        return self.closed

    def title(self):
        return self._title

    def goto(self, url, wait_until=None, timeout=None):
        self.url = url
        self.goto_calls.append((url, wait_until))
        return None

    def wait_for_selector(self, selector, timeout=None):
        self.wait_calls.append(("selector", selector))
        return None

    def wait_for_load_state(self, state, timeout=None):
        return None

    def wait_for_timeout(self, ms):
        return None

    def evaluate(self, script):
        self.evaluated.append(script)
        return self.evaluate_result

    def get_by_role(self, role, name=None):
        loc = FakeLocator(self, f"role:{name}")
        loc._exists = bool(self.consent_clicked)  # no consent dialog by default
        return loc

    def locator(self, selector):
        if selector not in self.locators:
            loc = FakeLocator(self, selector)
            loc._exists = False
            self.locators[selector] = loc
        return self.locators[selector]

    def get_by_text(self, text, exact=False):
        key = f"text:{text}"
        if key not in self.locators:
            self.locators[key] = FakeLocator(self, key)
        return self.locators[key]

    def inner_text(self, selector):
        return self.text_content

    def screenshot(self, type="png", quality=None):
        return self.screenshot_data

    def close(self):
        self.closed = True


class FakeContext:
    def __init__(self, page):
        self.pages = [page]
        self.closed = False
        self.new_pages = 0

    def new_page(self):
        self.new_pages += 1
        page = FakePage()
        self.pages.append(page)
        return page

    def close(self):
        self.closed = True


def make_tool_with_page(tmp_path: Path):
    page = FakePage()
    context = FakeContext(page)
    tool = BrowserTool({"_root": str(tmp_path), "headless": True, "profile_dir": "profile"})
    tool._context = context
    return tool, page, context


def test_schema_and_url_normalization(tmp_path: Path):
    tool, page, _ctx = make_tool_with_page(tmp_path)
    assert tool.schema()["function"]["name"] == "browser"
    actions = tool.schema()["function"]["parameters"]["properties"]["action"]["enum"]
    assert "youtube_search" in actions and "like" in actions and "close" in actions
    result = tool.run(action="open", url="example.com")
    assert "Opened https://example.com" in result.text
    assert page.goto_calls[0][0] == "https://example.com"
    with pytest.raises(ValueError):
        tool.run(action="open", url="")
    with pytest.raises(ValueError):
        tool.run(action="unknown")


def test_youtube_search_and_play(tmp_path: Path):
    tool, page, _ctx = make_tool_with_page(tmp_path)
    page.evaluate_result = [
        {"title": "First LTT video", "href": "https://www.youtube.com/watch?v=aaa"},
        {"title": "Second video", "href": "https://www.youtube.com/watch?v=bbb"},
        {"title": "", "href": "https://www.youtube.com/watch?v=skip"},
    ]
    result = tool.run(action="youtube_search", query="linus tech tips")
    assert "YouTube results for 'linus tech tips'" in result.text
    assert "1. First LTT video" in result.text and "2. Second video" in result.text
    assert "skip" not in result.text
    assert page.goto_calls[0][0] == "https://www.youtube.com/results?search_query=linus+tech+tips"
    assert len(tool._last_results) == 2

    played = tool.run(action="youtube_play", index=2)
    assert "Second video" in played.text
    assert page.goto_calls[-1][0] == "https://www.youtube.com/watch?v=bbb"
    with pytest.raises(ValueError):
        tool.run(action="youtube_play", index=5)

    tool2, _page2, _ = make_tool_with_page(tmp_path)
    with pytest.raises(RuntimeError):
        tool2.run(action="youtube_play", index=1)


def test_youtube_search_empty(tmp_path: Path):
    tool, page, _ctx = make_tool_with_page(tmp_path)
    page.evaluate_result = []
    result = tool.run(action="youtube_search", query="x")
    assert "No YouTube results" in result.text
    assert tool._last_results == []


def test_like_clicks_and_confirms(tmp_path: Path):
    tool, page, _ctx = make_tool_with_page(tmp_path)
    like_loc = page.locator("like-button-view-model button")
    like_loc._exists = True
    like_loc.attrs = {"aria-pressed": "false", "aria-label": "Like"}
    page.after_click_attrs = {"aria-pressed": "true", "aria-label": "Unlike"}
    result = tool.run(action="like")
    assert not result.is_error
    assert "confirmed" in result.text.lower()
    assert like_loc.clicks == 1


def test_like_skips_if_already_liked(tmp_path: Path):
    tool, page, _ctx = make_tool_with_page(tmp_path)
    like_loc = page.locator("like-button-view-model button")
    like_loc._exists = True
    like_loc.attrs = {"aria-pressed": "true", "aria-label": "Unlike"}
    result = tool.run(action="like")
    assert "already liked" in result.text.lower()
    assert like_loc.clicks == 0


def test_like_not_found_and_unconfirmed(tmp_path: Path):
    tool, page, _ctx = make_tool_with_page(tmp_path)
    result = tool.run(action="like")
    assert result.is_error and "Could not find" in result.text

    like_loc = page.locator("like-button-view-model button")
    like_loc._exists = True
    like_loc.attrs = {"aria-pressed": "false", "aria-label": "Like"}
    # after_click_attrs empty -> state stays false -> warning + sign-in hint
    result2 = tool.run(action="like")
    assert not result2.is_error
    assert "not confirmed" in result2.text and "sign-in" in result2.text


def test_youtube_latest_uses_channel_videos(tmp_path: Path):
    tool, page, _ctx = make_tool_with_page(tmp_path)
    # First evaluate returns the channel lookup, second returns video list.
    page.evaluate_result = {"name": "Linus Tech Tips", "href": "https://www.youtube.com/@LinusTechTips/videos"}
    real_evaluate = page.evaluate

    def evaluate(script):
        if "YOUTUBE_CHANNEL_JS" in script or "ytd-channel-renderer" in script:
            return {"name": "Linus Tech Tips", "href": "https://www.youtube.com/@LinusTechTips/videos"}
        return [{"title": "Newest LTT Video", "href": "https://www.youtube.com/watch?v=newest"}]

    page.evaluate = evaluate  # type: ignore[method-assign]
    result = tool.run(action="youtube_latest", query="Linus Tech Tips")
    assert "Newest LTT Video" in result.text
    assert "channel videos page" in result.text
    goto_urls = [u for u, _ in page.goto_calls]
    assert goto_urls[0] == "https://www.youtube.com/results?search_query=Linus+Tech+Tips"
    assert goto_urls[1] == "https://www.youtube.com/@LinusTechTips/videos"
    assert goto_urls[-1] == "https://www.youtube.com/watch?v=newest"
    assert tool._last_results and tool._last_results[0]["title"] == "Newest LTT Video"
    with pytest.raises(ValueError):
        tool.run(action="youtube_latest", query="")


class FakeBridge:
    def __init__(self, connected: bool = True):
        self.connected = connected
        self.commands: list[tuple[str, dict[str, Any]]] = []
        self.eval_results: list[dict[str, Any]] = []
        self.tab = {"id": 5, "url": "https://example.com/page", "title": "Example", "active": True}

    def is_connected(self) -> bool:
        return self.connected

    def wait_connected(self, timeout: float = 1.5) -> bool:
        return self.connected

    def run_command(self, action: str, params: dict[str, Any] | None = None, timeout: float = 30.0) -> Any:
        params = dict(params or {})
        self.commands.append((action, params))
        if action == "tabs_info":
            return {"tab": dict(self.tab)}
        if action in {"tabs_create", "tabs_update"}:
            self.tab = {
                "id": self.tab.get("id", 5) if action == "tabs_update" else self.tab.get("id", 5) + 1,
                "url": params.get("url", ""),
                "title": "Opened page",
                "active": True,
            }
            return {"tab": dict(self.tab)}
        if action == "tabs_close":
            return {"closed": int(params.get("tab_id", 0))}
        if action == "detach_all":
            return {"detached": 1}
        if action == "cdp":
            method = params.get("method")
            cdp_params = params.get("params") or {}
            if method == "Runtime.evaluate":
                if self.eval_results:
                    return self.eval_results.pop(0)
                return {
                    "result": {
                        "type": "object",
                        "value": {
                            "title": self.tab["title"],
                            "url": self.tab["url"],
                            "text": "Hello from user page",
                            "ok": True,
                            "found": True,
                            "selector": "like-button-view-model button",
                            "pressed": "false",
                            "label": "Like",
                        },
                    }
                }
            if method == "Page.captureScreenshot":
                return {"data": "iVBORw0KGgo="}
            if method == "Input.dispatchKeyEvent":
                return {}
            if method == "Page.enable":
                return {}
        raise RuntimeError(f"fake bridge cannot handle {action} {params}")


def test_browser_user_target_uses_extension_bridge_and_hidden_is_default(tmp_path: Path):
    default_tool = BrowserTool({"_root": str(tmp_path), "profile_dir": "profile"})
    assert default_tool.headless is True
    props = default_tool.schema()["function"]["parameters"]["properties"]
    assert "open_visible" in props["action"]["enum"] and "target" in props
    assert props["target"]["enum"] == ["own", "user"]

    bridge = FakeBridge(connected=True)
    tool = BrowserTool({"_root": str(tmp_path), "profile_dir": "profile", "_bridge": bridge})
    result = tool.run(action="open_visible", url="youtube.com")
    assert not result.is_error and "visible browser" in result.text
    assert ("tabs_create", {"url": "https://youtube.com", "active": True}) in bridge.commands
    assert tool._context is None  # own Playwright browser was not launched

    bridge.eval_results = [{"result": {"value": {"ok": True}}}]
    clicked = tool.run(action="click", target="user", selector="#buy")
    assert not clicked.is_error and "Clicked" in clicked.text
    cdp_call = bridge.commands[-1] if bridge.commands[-1][0] == "cdp" else bridge.commands[-2]
    assert cdp_call[0] == "cdp"

    bridge.eval_results = [{"result": {"value": {"ok": True}}}]
    filled = tool.run(action="fill", target="user", selector="#q", value="phone", press_enter=True)
    assert not filled.is_error and "Filled #q" in filled.text
    key_events = [p for a, p in bridge.commands if a == "cdp" and p.get("method") == "Input.dispatchKeyEvent"]
    assert len(key_events) == 2 and key_events[0]["params"]["key"] == "Enter"

    bridge.eval_results = [{"result": {"value": {"title": "T", "url": "https://u", "text": "Page body text"}}}]
    txt = tool.run(action="text", target="user")
    assert "Page body text" in txt.text and "Title: T" in txt.text


def test_browser_user_target_offers_extension_install_when_missing(tmp_path: Path):
    bridge = FakeBridge(connected=False)
    opened: list[Path] = []
    tool = BrowserTool(
        {
            "_root": str(tmp_path),
            "profile_dir": "profile",
            "_bridge": bridge,
            "_open_extension_install": lambda path: opened.append(Path(path)),
        }
    )
    result = tool.run(action="open_visible", url="youtube.com")
    assert result.is_error
    assert "Browser Bridge" in result.text and "chrome://extensions" in result.text
    assert opened and opened[0].name == "chrome-extension"
    assert (opened[0] / "manifest.json").is_file()
    # Offer/helper is not spammed on repeated calls.
    tool.run(action="open_visible", url="youtube.com")
    assert len(opened) == 1
    install = tool.run(action="install_extension")
    assert not install.is_error and "chrome://extensions" in install.text
    assert len(opened) == 2


def test_generic_actions_and_close(tmp_path: Path):
    tool, page, ctx = make_tool_with_page(tmp_path)
    page.text_content = "Hello   world\nfrom page"
    text = tool.run(action="text")
    assert "Hello world from page" in text.text and "Test Page" in text.text

    click_loc = page.locator("#submit")
    click_loc._exists = True
    tool.run(action="click", selector="#submit")
    assert click_loc.clicks == 1

    text_loc = page.get_by_text("More")
    tool.run(action="click", text="More")
    assert text_loc.clicks == 1

    fill_loc = page.locator("#q")
    fill_loc._exists = True
    tool.run(action="fill", selector="#q", value="search", press_enter=True)
    assert fill_loc.filled == "search" and fill_loc.enter_pressed is True

    tool.run(action="press", key="PageDown")
    assert page.keys_pressed == ["PageDown"]

    shot = tool.run(action="page_screenshot")
    assert shot.images and shot.images[0].data == page.screenshot_data

    closed = tool.run(action="close")
    assert "Closed current tab" in closed.text
    assert page.closed is True

    tool.run(action="close_browser")
    assert ctx.closed is True and tool._context is None


def test_channel_detection_prefers_existing_chrome(monkeypatch, tmp_path: Path):
    tool, _page, _ctx = make_tool_with_page(tmp_path)
    existing = {r"C:\Program Files\Google\Chrome\Application\chrome.exe"}
    monkeypatch.setattr("os.path.isfile", lambda p: p in existing)
    assert tool._pick_channel() == "chrome"
    monkeypatch.setattr("os.path.isfile", lambda p: False)
    assert tool._pick_channel() == ""
    tool.channel = "msedge"
    assert tool._pick_channel() == "msedge"


def test_browser_bridge_server_poll_result_and_status():
    import threading

    import httpx

    from mydive.tools.browser_bridge import BrowserBridgeNotConnected, BrowserBridgeServer

    server = BrowserBridgeServer(port=0, port_attempts=1)
    base = f"http://127.0.0.1:{server.port}"
    client = httpx.Client()
    try:
        assert not server.is_connected()
        with pytest.raises(BrowserBridgeNotConnected):
            server.run_command("tabs_info")
        ping = client.get(base + "/ping").json()
        assert ping["ok"] and ping["app"] == "MyDive"
        poll = client.get(base + "/poll?client=test-client").json()
        assert poll["ok"] and poll["command"] is None
        assert server.is_connected()

        results: list[Any] = []

        def worker() -> None:
            results.append(server.run_command("tabs_info", {"x": 1}, timeout=3.0))

        thread = threading.Thread(target=worker)
        thread.start()
        command = None
        for _ in range(30):
            poll = client.get(base + "/poll?client=test-client").json()
            command = poll.get("command")
            if command:
                break
            import time as _time

            _time.sleep(0.02)
        assert command and command["action"] == "tabs_info" and command["params"] == {"x": 1}
        post = client.post(
            base + "/result",
            json={"id": command["id"], "ok": True, "result": {"tab": {"id": 1, "url": "https://x"}}, "error": ""},
        )
        assert post.status_code == 200
        thread.join(timeout=2.0)
        assert results and results[0]["tab"]["url"] == "https://x"
        status = client.get(base + "/status").json()
        assert status["connected"] is True and status["port"] == server.port
    finally:
        client.close()
        server.stop()



def test_browser_tabs_print_pdf_and_batch_text_own(tmp_path: Path):
    tool, page, ctx = make_tool_with_page(tmp_path)
    page.url = "https://example.com/"
    saved_pdfs: list[str] = []
    page.pdf = lambda **kwargs: (Path(kwargs["path"]).write_bytes(b"%PDF-1.4"), saved_pdfs.append(kwargs["path"]))  # type: ignore[attr-defined]

    pdf = tool.run(action="print_pdf")
    assert not pdf.is_error and "Printed page to PDF" in pdf.text
    assert saved_pdfs and Path(saved_pdfs[0]).is_file()
    assert str(saved_pdfs[0]).startswith(tempfile.gettempdir())
    explicit = tmp_path / "out.pdf"
    pdf2 = tool.run(action="print_pdf", output_path=str(explicit))
    assert not pdf2.is_error and explicit.read_bytes().startswith(b"%PDF")

    created = tool.run(action="tabs", tab_action="new", url="example.org")
    assert not created.is_error and ctx.new_pages == 1
    listed = tool.run(action="tabs", tab_action="list")
    assert "Open tabs (2)" in listed.text
    switched = tool.run(action="tabs", tab_action="switch", index=1)
    assert not switched.is_error
    closed = tool.run(action="tabs", tab_action="close", index=2)
    assert not closed.is_error and len([p for p in ctx.pages if not p.is_closed()]) == 1

    batch = tool.run(action="batch_text", urls=["example.com/a", "example.com/b"], max_chars=50)
    assert not batch.is_error and "errors=0" in batch.text
    assert "[1] https://example.com/a" in batch.text and "Hello page text" in batch.text
    assert "[2] https://example.com/b" in batch.text


class _TabsBridge:
    connected = True

    def __init__(self):
        self.commands: list[tuple[str, dict[str, Any]]] = []
        self.tabs = [
            {"id": 11, "url": "https://a.test", "title": "Alpha", "active": True},
            {"id": 12, "url": "https://b.test", "title": "Beta", "active": False},
        ]
        self.next_id = 20

    def is_connected(self):
        return self.connected

    def wait_connected(self, timeout=1.5):
        return self.connected

    def run_command(self, action: str, params: dict[str, Any] | None = None, timeout: float = 30.0):
        params = dict(params or {})
        self.commands.append((action, params))
        if action == "tabs_list":
            return {"tabs": [dict(t) for t in self.tabs]}
        if action == "tabs_info":
            active = next((t for t in self.tabs if t.get("active")), self.tabs[0] if self.tabs else None)
            return {"tab": dict(active) if active else None}
        if action == "tabs_create":
            tab = {"id": self.next_id, "url": params.get("url", ""), "title": "Created", "active": bool(params.get("active", True))}
            self.next_id += 1
            if tab["active"]:
                for item in self.tabs:
                    item["active"] = False
            self.tabs.append(tab)
            return {"tab": dict(tab)}
        if action == "tabs_activate":
            for item in self.tabs:
                item["active"] = str(item["id"]) == str(params.get("tab_id"))
            active = next((t for t in self.tabs if t["active"]), None)
            return {"tab": dict(active) if active else None}
        if action == "tabs_update":
            tab = next((t for t in self.tabs if str(t["id"]) == str(params.get("tab_id"))), None)
            if tab is not None:
                tab["url"] = params.get("url", tab.get("url", ""))
                tab["title"] = "Updated"
                if params.get("active"):
                    for item in self.tabs:
                        item["active"] = item is tab
            return {"tab": dict(tab) if tab else None}
        if action == "tabs_close":
            self.tabs = [t for t in self.tabs if str(t["id"]) != str(params.get("tab_id"))]
            return {"closed": params.get("tab_id")}
        if action == "cdp":
            method = params.get("method")
            if method == "Page.printToPDF":
                return {"data": "JVBERi0xLjQ="}  # %PDF-1.4
            if method == "Page.enable":
                return {}
            if method == "Runtime.evaluate":
                tab_id = params.get("tab_id")
                tab = next((t for t in self.tabs if str(t["id"]) == str(tab_id)), None)
                return {"result": {"value": {"title": tab["title"] if tab else "", "url": tab["url"] if tab else "", "text": f"Body {tab_id}"}}}
        raise RuntimeError(f"fake tabs bridge cannot handle {action} {params}")


def test_browser_user_tabs_management_pdf_and_batch(tmp_path: Path):
    bridge = _TabsBridge()
    tool = BrowserTool({"_root": str(tmp_path), "profile_dir": "profile", "_bridge": bridge})
    listed = tool.run(action="tabs", target="user", tab_action="list")
    assert "Alpha" in listed.text and "Beta" in listed.text and "* 1." in listed.text
    switched = tool.run(action="tabs", target="user", tab_action="switch", title="Beta")
    assert not switched.is_error and any(a == "tabs_activate" and p.get("tab_id") == 12 for a, p in bridge.commands)
    created = tool.run(action="tabs", target="user", tab_action="new", url="example.com")
    assert not created.is_error and any(a == "tabs_create" for a, _ in bridge.commands)
    pdf_path = tmp_path / "user.pdf"
    pdf = tool.run(action="print_pdf", target="user", output_path=str(pdf_path))
    assert not pdf.is_error and pdf_path.is_file() and pdf_path.read_bytes().startswith(b"%PDF")
    batch = tool.run(action="batch_text", target="user", urls=["example.com/x", "example.com/y"], close_tabs=True)
    assert not batch.is_error and "Body" in batch.text and "errors=0" in batch.text
    batch_creates = [p for a, p in bridge.commands if a == "tabs_create" and str(p.get("url", "")).startswith("https://example.com/x")]
    assert len(batch_creates) == 1
    batch_tab_id = bridge.tabs[-1]["id"] if bridge.tabs else None
    assert any(a == "tabs_update" for a, _ in bridge.commands)
    closed = tool.run(action="tabs", target="user", tab_action="close", tab_id=12)
    assert not closed.is_error and any(a == "tabs_close" and p.get("tab_id") == 12 for a, p in bridge.commands)
    # batch_text closes its single scratch tab when close_tabs is omitted (default true)
    before = len(bridge.commands)
    batch2 = tool.run(action="batch_text", target="user", urls=["example.com/z", "example.com/w"])
    assert not batch2.is_error and "errors=0" in batch2.text
    new_cmds = bridge.commands[before:]
    created = [p for a, p in new_cmds if a == "tabs_create"]
    closed_ids = [str(p.get("tab_id")) for a, p in new_cmds if a == "tabs_close"]
    assert len(created) == 1 and str(created[0].get("url", "")).startswith("https://example.com/z")
    # batch2 closes the single tab it opened
    assert len([a for a, _ in new_cmds if a == "tabs_update"]) == 1
    assert closed_ids, "batch_text must close its scratch tab by default"


def test_browser_user_open_reuses_active_tab_by_default(tmp_path: Path):
    bridge = _TabsBridge()
    tool = BrowserTool({"_root": str(tmp_path), "profile_dir": "profile", "_bridge": bridge})
    result = tool.run(action="open", target="user", url="example.com/new")
    assert not result.is_error
    assert not any(a == "tabs_create" for a, _ in bridge.commands)
    assert any(a == "tabs_update" and p.get("tab_id") == 11 for a, p in bridge.commands)
    bridge.commands.clear()
    visible = tool.run(action="open_visible", url="example.com/visible")
    assert not visible.is_error
    assert any(a == "tabs_create" for a, _ in bridge.commands)


def test_browser_own_profile_lock_falls_back_to_isolated_temp_profile(tmp_path: Path, monkeypatch):
    tool = BrowserTool({"_root": str(tmp_path), "profile_dir": "locked-profile", "headless": True})
    profile = tmp_path / "locked-profile"
    profile.mkdir()
    calls: list[str] = []

    class FakeContext:
        def __init__(self, path):
            self.pages = [FakePage()]
            self.closed = False
            self.path = path
        def new_page(self):
            page = FakePage()
            self.pages.append(page)
            return page
        def close(self):
            self.closed = True
            self.pages = []

    def fake_launch(path):
        calls.append(str(path))
        if Path(path) == profile:
            raise RuntimeError("TargetClosedError: profile locked")
        return FakeContext(path)

    tool._launch_persistent = fake_launch  # type: ignore[method-assign]
    page = tool._ensure_page()
    assert page is not None
    assert len(calls) == 2
    assert Path(calls[0]) == profile and Path(calls[1]) != profile
    assert tool._temp_profile_dir is not None and tool._temp_profile_dir.is_dir()
    temp_dir = tool._temp_profile_dir
    tool.close()
    assert tool._context is None
    assert not temp_dir.exists()


def _run_in_thread(fn):
    import threading

    holder: dict[str, object] = {}

    def target() -> None:
        try:
            holder["value"] = fn()
        except BaseException as exc:  # noqa: BLE001
            holder["error"] = exc

    thread = threading.Thread(target=target)
    thread.start()
    thread.join(timeout=5.0)
    assert not thread.is_alive()
    if "error" in holder:
        raise holder["error"]  # type: ignore[misc]
    return holder.get("value")


def test_own_browser_uses_one_owner_thread_across_agent_tool_threads(tmp_path: Path):
    import threading

    owner_threads: list[int] = []
    launch_threads: list[int] = []

    class TrackingPage(FakePage):
        def goto(self, url, wait_until=None, timeout=None):
            owner_threads.append(threading.get_ident())
            return super().goto(url, wait_until=wait_until, timeout=timeout)

    class TrackingContext:
        def __init__(self):
            self.pages = [TrackingPage()]
            self.closed = False
            self.new_pages = 0

        def new_page(self):
            owner_threads.append(threading.get_ident())
            self.new_pages += 1
            page = TrackingPage()
            self.pages.append(page)
            return page

        def close(self):
            self.closed = True
            self.pages = []

    def fake_launch(path):
        launch_threads.append(threading.get_ident())
        return TrackingContext()

    tool = BrowserTool({"_root": str(tmp_path), "profile_dir": "profile", "headless": True})
    tool._launch_persistent = fake_launch  # type: ignore[method-assign]
    try:
        first = _run_in_thread(lambda: tool.run(action="open", url="example.com/one"))
        second = _run_in_thread(
            lambda: tool.run(action="batch_text", urls=["example.com/a", "example.com/b"])
        )
        assert first and not first.is_error
        assert second and not second.is_error and "errors=0" in second.text
        # The persistent context/Playwright objects live on one dedicated owner
        # thread even though each tool call arrives on a different short-lived thread.
        assert len(launch_threads) == 1
        assert len(set(owner_threads)) == 1
        assert set(owner_threads) == set(launch_threads)
        assert tool._context is not None and len(tool._context.pages) >= 1
    finally:
        tool.close()


def test_own_batch_text_recovers_after_playwright_connection_closed(tmp_path: Path):
    launches: list[str] = []
    contexts: list[Any] = []

    class TargetClosedError(RuntimeError):
        pass

    class FlakyContext:
        def __init__(self):
            self.pages = [FakePage()]
            self.closed = False
            self.fail_new_page = len(contexts) == 0

        def new_page(self):
            if self.fail_new_page:
                self.fail_new_page = False
                raise TargetClosedError("Playwright connection closed")
            page = FakePage()
            self.pages.append(page)
            return page

        def close(self):
            self.closed = True
            self.pages = []

    def fake_launch(path):
        launches.append(str(path))
        context = FlakyContext()
        contexts.append(context)
        return context

    tool = BrowserTool({"_root": str(tmp_path), "profile_dir": "profile", "headless": True})
    tool._launch_persistent = fake_launch  # type: ignore[method-assign]
    try:
        result = tool.run(action="batch_text", urls=["example.com/a", "example.com/b"])
        assert not result.is_error
        assert "errors=0" in result.text and "Hello page text" in result.text
        assert len(launches) == 2
        assert contexts[0].closed is True and contexts[1].closed is False
        assert tool._context is contexts[1]
    finally:
        tool.close()
