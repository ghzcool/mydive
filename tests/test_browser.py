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
