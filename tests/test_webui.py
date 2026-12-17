"""Tests for the local web UI server and the webui agent tool."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from mydive.tools.webui import WebUITool
from mydive.webui import WebUIServer, inject_page_script


def _http(method: str, url: str, payload: dict | None = None) -> tuple[int, bytes, dict]:
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read(), dict(response.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


class _FakeOverlay:
    def __init__(self, events: list[str] | None = None):
        self.shows: list[dict] = []
        self.events = events if events is not None else []

    def show(self, **kwargs):
        self.shows.append(kwargs)
        self.events.append(f"show {kwargs.get('block_id')}")
        return {
            "id": kwargs.get("block_id"),
            "kind": kwargs.get("kind"),
            "url": kwargs.get("url"),
            "visible": True,
            "header": kwargs.get("header", True),
        }


def test_webui_server_and_tool_create_show_events(tmp_path: Path, monkeypatch):
    server = WebUIServer(tmp_path, port=0).start()
    overlay = _FakeOverlay()
    tool = WebUITool({"_root": str(tmp_path), "_webui_server": server, "_overlay": overlay})
    try:
        status = json.loads(tool.run(action="status").text)
        assert status["running"] is True and status["port"] == server.port
        assert status["url"].startswith("http://127.0.0.1:")

        created = json.loads(
            tool.run(
                action="create",
                id="quiz",
                title="Викторина",
                html='<!doctype html><html><body><button id="yes" data-value="ok">Да</button>'
                '<input id="name" name="name"><form><button id="send">Отправить</button></form></body></html>',
            ).text
        )
        assert created["id"] == "quiz" and created["title"] == "Викторина"
        assert created["url"].endswith("/p/quiz")
        html_path = tmp_path / ".mydive" / "webui" / "pages" / "quiz.html"
        assert html_path.is_file()

        # Served page includes the injected event shim.
        code, body, headers = _http("GET", created["url"])
        assert code == 200
        text = body.decode("utf-8")
        assert "window.mydive" in text and "data-mydive-event" in text
        assert "id=\"yes\"" in text

        # Page APIs work over HTTP.
        code, body, _ = _http("GET", server.base_url + "/api/pages")
        assert code == 200 and json.loads(body)["pages"][0]["id"] == "quiz"
        code, body, _ = _http(
            "POST",
            server.base_url + "/api/pages",
            {"title": "API page", "html": "<h1>API</h1>"},
        )
        assert code == 201
        api_page = json.loads(body)
        assert api_page["id"].startswith("page-")

        # Button event endpoint stores the click for the LLM.
        code, body, _ = _http(
            "POST",
            server.base_url + "/api/pages/quiz/event",
            {"type": "click", "id": "yes", "value": "ok", "text": "Да", "client_x": 12, "client_y": 34},
        )
        assert code == 200 and json.loads(body)["ok"] is True
        events = json.loads(tool.run(action="events", page_id="quiz").text)
        assert events["count"] == 1
        event = events["events"][0]
        assert event["page_id"] == "quiz" and event["type"] == "click"
        assert event["id"] == "yes" and event["value"] == "ok" and event["client_x"] == 12
        # Queue was drained.
        assert json.loads(tool.run(action="events", page_id="quiz").text)["count"] == 0

        # wait_events wakes up when an event arrives later.
        def post_later():
            time.sleep(0.25)
            _http(
                "POST",
                server.base_url + "/api/pages/quiz/event",
                {"type": "change", "id": "name", "value": "Павел"},
            )

        thread = threading.Thread(target=post_later, daemon=True)
        thread.start()
        waited = json.loads(tool.run(action="wait_events", page_id="quiz", timeout_s=3).text)
        thread.join(2)
        assert waited["count"] == 1 and waited["timed_out"] is False
        assert waited["events"][0]["value"] == "Павел"

        # Short wait without events returns timed_out.
        empty = json.loads(tool.run(action="wait_events", page_id="quiz", timeout_s=0.1).text)
        assert empty["count"] == 0 and empty["timed_out"] is True

        # show target=overlay creates a web overlay block with the page URL.
        shown = json.loads(
            tool.run(action="show", id="quiz", target="overlay", group="опрос", width=500, height=400).text
        )
        assert shown["shown_in"] == "overlay"
        assert overlay.shows and overlay.shows[-1]["kind"] == "web"
        assert overlay.shows[-1]["url"] == created["url"]
        assert overlay.shows[-1]["group"] == "опрос"
        assert shown["block"]["url"] == created["url"]

        # show target=browser uses webbrowser.open.
        opened: list[str] = []
        monkeypatch.setattr("mydive.tools.webui.webbrowser.open", lambda url: opened.append(url) or True)
        shown_browser = json.loads(tool.run(action="show", id="quiz", target="browser").text)
        assert shown_browser["shown_in"] == "browser" and opened == [created["url"]]

        # update/get/list/delete.
        updated = json.loads(tool.run(action="update", id="quiz", html="<p>Новый текст</p>").text)
        assert updated["id"] == "quiz"
        got = json.loads(tool.run(action="get", id="quiz").text)
        assert "Новый текст" in got["html"]
        listed = json.loads(tool.run(action="list").text)
        assert {p["id"] for p in listed["pages"]} == {"quiz", api_page["id"]}
        deleted = json.loads(tool.run(action="delete", id=api_page["id"]).text)
        assert deleted["deleted"] == api_page["id"]
        code, _, _ = _http("GET", server.base_url + "/p/" + api_page["id"])
        assert code == 404

        # HTTP update/delete endpoints.
        code, body, _ = _http(
            "PUT", server.base_url + "/api/pages/quiz", {"html": "<p>Через API</p>", "title": "API"}
        )
        assert code == 200 and json.loads(body)["title"] == "API"
        code, body, _ = _http("DELETE", server.base_url + "/api/pages/quiz")
        assert code == 200 and json.loads(body)["deleted"] == "quiz"
    finally:
        server.stop()


def test_inject_page_script_and_bad_requests(tmp_path: Path):
    assert "</body>" in inject_page_script("<html><body><h1>x</h1></body></html>", "p").lower()
    assert inject_page_script("<p>x</p>", "p1").rstrip().endswith("</script>")
    server = WebUIServer(tmp_path, port=0).start()
    try:
        tool = WebUITool({"_root": str(tmp_path), "_webui_server": server})
        try:
            tool.run(action="create", id="bad id!", html="<p>x</p>")
            raise AssertionError("invalid id should fail")
        except ValueError:
            pass
        try:
            tool.run(action="create")
            raise AssertionError("html required")
        except ValueError:
            pass
        code, _, _ = _http("GET", server.base_url + "/p/missing")
        assert code == 404
        code, _, _ = _http("POST", server.base_url + "/api/pages/missing/event", {"type": "click"})
        # Event endpoint accepts events for any page id (page may have been removed); it returns ok.
        assert code == 200
        assert json.loads(tool.run(action="events").text)["count"] == 1
    finally:
        server.stop()
