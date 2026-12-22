"""Tests for overlay groups, persistence, scrolling, video and website blocks."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QTWEBENGINE_DISABLE_SANDBOX", "1")
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu --no-sandbox")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mydive.tools.overlay import OverlayTool  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    return app


def test_overlay_groups_assign_filter_hide_show_clear(qapp, tmp_path: Path):
    from mydive.desktop.overlay import OverlayManager

    manager = OverlayManager(root=tmp_path)
    try:
        game1 = manager.show(kind="text", text="Счёт", group="игры", x=10, y=10, width=200, height=100)
        game2 = manager.show(kind="text", text="Жизни", group="игры", x=30, y=30, width=200, height=100)
        recipe = manager.show(kind="text", text="Рецепт", group="рецепт", x=50, y=50, width=200, height=100)
        plain = manager.show(kind="text", text="Без группы", x=70, y=70, width=200, height=100)
        qapp.processEvents()
        assert game1["group"] == "игры" and recipe["group"] == "рецепт" and plain["group"] == ""
        # Group is invisible metadata: it must not appear in the title.
        assert "игры" not in manager._blocks[game1["id"]].title_text()
        groups = {entry["group"]: entry for entry in manager.list_groups()}
        assert groups["игры"]["count"] == 2 and groups["игры"]["visible"] == 2
        assert groups["рецепт"]["count"] == 1
        assert [b["id"] for b in manager.list_blocks(group="игры")] == [game1["id"], game2["id"]]

        hidden = manager.hide_group(group="игры")
        assert hidden["hidden"] == 2
        assert not manager._blocks[game1["id"]].isVisible()
        assert not manager._blocks[game2["id"]].isVisible()
        assert manager._blocks[recipe["id"]].isVisible()
        shown = manager.show_group(group="игры")
        assert shown["shown"] == 2
        assert all(b["visible"] for b in manager.list_blocks(group="игры"))

        # Tool actions use the same group operations.
        tool = OverlayTool({"_overlay": manager})
        assert '"hidden": 2' in tool.run(action="hide_group", group="игры").text
        assert '"shown": 2' in tool.run(action="show_group", group="игры").text
        listed_groups = tool.run(action="list_groups").text
        assert "игры" in listed_groups and "рецепт" in listed_groups
        assert '"group": "игры"' in tool.run(action="list", group="игры").text
        # clear by group removes only that group's blocks.
        cleared = tool.run(action="clear", group="рецепт").text
        assert '"removed": 1' in cleared
        ids = {b["id"] for b in manager.list_blocks()}
        assert recipe["id"] not in ids and game1["id"] in ids and game2["id"] in ids
        # assigning a new group updates an existing block
        updated = manager.update(block_id=plain["id"], group="новое")
        assert updated["group"] == "новое"
    finally:
        manager.close_all()


def test_overlay_scroll_tool_actions(qapp, tmp_path: Path):
    from mydive.desktop.overlay import OverlayManager

    manager = OverlayManager(root=tmp_path)
    try:
        long_html = "<p>" + ("Очень длинный текст для проверки прокрутки. " * 60) + "</p>"
        info = manager.show(kind="text", html=long_html, x=20, y=20, width=320, height=160)
        qapp.processEvents()
        assert info["scroll_max"] > 0 and info["scroll_value"] == 0
        tool = OverlayTool({"_overlay": manager})
        down = tool.run(action="scroll", id=info["id"], direction="down", amount=120)
        assert not down.is_error
        data = __import__("json").loads(down.text)
        assert data["scroll_value"] == 120
        assert data["scroll_max"] > 120
        bottom = __import__("json").loads(
            tool.run(action="scroll", id=info["id"], direction="bottom").text
        )
        assert bottom["scroll_value"] == bottom["scroll_max"]
        half = __import__("json").loads(
            tool.run(action="scroll", id=info["id"], percent=50).text
        )
        assert abs(half["scroll_value"] - round(half["scroll_max"] * 0.5)) <= 1
        top = __import__("json").loads(tool.run(action="scroll", id=info["id"], direction="top").text)
        assert top["scroll_value"] == 0
        got = __import__("json").loads(tool.run(action="get", id=info["id"]).text)
        assert "scroll_value" in got and "scroll_max" in got
    finally:
        manager.close_all()


def test_overlay_persistence_restores_blocks_groups_and_visibility(qapp, tmp_path: Path):
    from PIL import Image

    from mydive.desktop.overlay import OverlayManager

    image_path = tmp_path / "pic.png"
    Image.new("RGB", (120, 80), "blue").save(image_path)
    manager = OverlayManager(root=tmp_path, persist=True)
    try:
        first = manager.show(
            kind="text",
            block_id="note",
            html="<b>Сохрани меня</b>",
            title="Заголовок",
            group="игры",
            x=40,
            y=50,
            width=300,
            height=180,
            background="#202830",
            opacity=0.8,
            border=False,
        )
        second = manager.show(
            kind="image",
            block_id="pic",
            image_path=str(image_path),
            group="рецепт",
            x=500,
            y=120,
            width=260,
            height=220,
            header=False,
        )
        manager.hide(block_id=second["id"])
        # simulate user drag/resize
        window = manager._blocks["note"]
        window.move(60, 70)
        window.resize(340, 200)
        window.geometry_changed.emit()
        qapp.processEvents()
        assert first["group"] == "игры"
    finally:
        manager.close_all()
    state_file = tmp_path / ".mydive" / "overlays.json"
    assert state_file.is_file()

    restored = OverlayManager(root=tmp_path, persist=True)
    try:
        blocks = {b["id"]: b for b in restored.list_blocks()}
        assert set(blocks) == {"note", "pic"}
        note = blocks["note"]
        assert note["kind"] == "text" and note["group"] == "игры" and note["visible"] is True
        assert note["border"] is False and note["header"] is True
        assert note["title"].endswith("Заголовок")
        assert (note["x"], note["y"], note["width"], note["height"]) == (60, 70, 340, 200)
        assert "Сохрани меня" in restored.get(block_id="note")["html"]
        pic = blocks["pic"]
        assert pic["kind"] == "image" and pic["group"] == "рецепт" and pic["visible"] is False
        assert pic["header"] is False
        assert Path(pic["image_path"]).is_file()
        assert restored.get(block_id="pic")["group"] == "рецепт"
        # hidden group remains hidden until show_group
        restored.show_group(group="рецепт")
        assert restored.get(block_id="pic")["visible"] is True
    finally:
        restored.close_all()


def test_overlay_header_context_menu_hide_delete_and_fullscreen(qapp, tmp_path: Path):
    from PySide6.QtCore import QPoint
    from mydive.desktop.overlay import HEADER_HEIGHT, OverlayManager

    events: list[str] = []
    manager = OverlayManager(root=tmp_path, persist=True, on_change=events.append)
    try:
        manager.show(
            kind="text",
            block_id="hdr",
            text="Header menu block",
            x=100,
            y=120,
            width=320,
            height=220,
            header=True,
            border=False,
        )
        qapp.processEvents()
        window = manager._blocks["hdr"]
        assert window.is_header_menu_pos(QPoint(10, 0)) is True
        assert window.is_header_menu_pos(QPoint(10, HEADER_HEIGHT)) is True
        assert window.is_header_menu_pos(QPoint(10, HEADER_HEIGHT + 1)) is False
        original_geometry = window.geometry().getRect()

        menu = window.build_header_context_menu(QPoint(150, 100))
        actions = {action.text(): action for action in menu.actions() if not action.isSeparator()}
        assert list(actions) == ["Скрыть", "Удалить", "Весь экран"]

        actions["Весь экран"].trigger()
        qapp.processEvents()
        assert window.is_fullscreen() is True
        assert window.geometry().getRect() == qapp.primaryScreen().geometry().getRect()
        # Header stays visible so the user can right-click it again to restore,
        # and the original border/header parameters are remembered.
        assert window.show_header() is True and window.show_border() is False
        assert manager.get(block_id="hdr")["fullscreen"] is True
        saved = json.loads((tmp_path / ".mydive" / "overlays.json").read_text(encoding="utf-8"))
        assert (saved["blocks"][0]["x"], saved["blocks"][0]["y"], saved["blocks"][0]["width"], saved["blocks"][0]["height"]) == (
            100, 120, 320, 220
        )

        menu2 = window.build_header_context_menu(QPoint(150, 100))
        actions2 = {action.text(): action for action in menu2.actions() if not action.isSeparator()}
        assert list(actions2) == ["Скрыть", "Удалить", "Восстановить размер"]
        actions2["Восстановить размер"].trigger()
        qapp.processEvents()
        assert window.is_fullscreen() is False
        assert window.geometry().getRect() == original_geometry
        assert window.show_header() is True and window.show_border() is False

        # contextMenuEvent handles the header and ignores the content body.
        opened: list[QPoint] = []

        class FakeMenu:
            def exec(self, pos):
                opened.append(pos)
                return None

        original_builder = window.build_header_context_menu
        window.build_header_context_menu = lambda pos: FakeMenu()  # type: ignore[method-assign]

        class FakeEvent:
            def __init__(self, pos: QPoint):
                self._pos = pos
                self.accepted = False
                self.ignored = False

            def pos(self):
                return self._pos

            def globalPos(self):
                return QPoint(500, 500)

            def accept(self):
                self.accepted = True

            def ignore(self):
                self.ignored = True

        body_event = FakeEvent(QPoint(20, HEADER_HEIGHT + 4))
        window.contextMenuEvent(body_event)
        assert body_event.ignored and not opened
        header_event = FakeEvent(QPoint(20, 8))
        window.contextMenuEvent(header_event)
        assert header_event.accepted and opened == [QPoint(500, 500)]
        window.build_header_context_menu = original_builder  # type: ignore[method-assign]

        # "Скрыть" hides the block and persists visibility.
        window.build_header_context_menu(QPoint(150, 100)).actions()[0].trigger()
        qapp.processEvents()
        assert not window.isVisible()
        assert manager.list_blocks()[0]["visible"] is False
        saved = json.loads((tmp_path / ".mydive" / "overlays.json").read_text(encoding="utf-8"))
        assert saved["blocks"][0]["visible"] is False
        manager.show(block_id="hdr")
        qapp.processEvents()
        assert window.isVisible()

        # "Удалить" removes the block completely and persists the removal.
        window.build_header_context_menu(QPoint(150, 100)).actions()[1].trigger()
        qapp.processEvents()
        assert manager.list_blocks() == []
        saved = json.loads((tmp_path / ".mydive" / "overlays.json").read_text(encoding="utf-8"))
        assert saved["blocks"] == []
        assert any("[overlay] hide hdr" in event for event in events)
    finally:
        manager.close_all()


def test_overlay_video_controls_and_fading_hud(qapp, tmp_path: Path):
    from mydive.desktop.overlay import HEADER_HEIGHT, OverlayManager

    video_file = tmp_path / "clip.mp4"
    video_file.write_bytes(b"fake-video")
    manager = OverlayManager(root=tmp_path, persist=True)
    try:
        info = manager.show(
            kind="video",
            block_id="vid",
            video_path=str(video_file),
            autoplay=False,
            loop=True,
            volume=50,
            x=100,
            y=100,
            width=400,
            height=260,
        )
        qapp.processEvents()
        assert info["kind"] == "video" and info["video_path"] == str(video_file.resolve())
        assert info["loop"] is True and info["volume"] == 50 and info["fullscreen"] is False
        assert "remaining" in info and "remaining_text" in info and "position_text" in info
        window = manager._blocks["vid"]

        tool = OverlayTool({"_overlay": manager})
        vol = __import__("json").loads(tool.run(action="video", id="vid", video_action="volume", volume=30).text)
        assert vol["volume"] == 30
        muted = __import__("json").loads(tool.run(action="video", id="vid", video_action="mute").text)
        assert muted["muted"] is True and muted["video_action"] == "mute"
        muted2 = __import__("json").loads(tool.run(action="video", id="vid", video_action="mute").text)
        assert muted2["muted"] is False
        seek = __import__("json").loads(
            tool.run(action="video", id="vid", video_action="seek", position=12.5).text
        )
        assert "position" in seek and "remaining" in seek
        hud = window._video_view.hud_state()
        assert hud["icon"] == "forward" and hud["icon_alpha"] > 0
        assert hud["progress_alpha"] > 0
        status = __import__("json").loads(tool.run(action="video", id="vid", video_action="status").text)
        assert status["video_action"] == "status" and status["remaining_text"].count(":") == 1
        fs = __import__("json").loads(
            tool.run(action="video", id="vid", video_action="fullscreen", fullscreen=True).text
        )
        assert fs["fullscreen"] is True
        # Fullscreen temporarily hides header and border for edge-to-edge video.
        assert window.show_header() is False and window.show_border() is False
        assert window._content_margins() == (0, 0, window.width(), window.height())
        fs2 = __import__("json").loads(
            tool.run(action="video", id="vid", video_action="fullscreen", fullscreen=False).text
        )
        assert fs2["fullscreen"] is False
        assert window.show_header() is True and window.show_border() is True
        # Explicit border=false stays off and persists with the block.
        borderless = manager.update(block_id="vid", border=False)
        qapp.processEvents()
        assert borderless["border"] is False and window.show_border() is False
        assert window._content_margins() == (0, HEADER_HEIGHT, window.width(), window.height() - HEADER_HEIGHT)
        manager.update(block_id="vid", border=True)

        # Fade-out: force the hold periods into the past and tick the HUD timers.
        view = window._video_view
        view.show_action_icon("play", hold_ms=1000, fade_ms=200)
        view.show_progress(50, 100, hold_ms=1000)
        view._icon_hold_until = time.monotonic() - 1
        view._progress_hold_until = time.monotonic() - 1
        view._last_tick = time.monotonic() - 0.15
        view._tick()
        assert view.hud_state()["icon_alpha"] < 1.0
        assert view.hud_state()["progress_alpha"] < 1.0
        for _ in range(10):
            view._last_tick = time.monotonic() - 0.3
            view._tick()
        assert view.hud_state()["icon_alpha"] == 0.0
        assert view.hud_state()["progress_alpha"] == 0.0
        assert view.hud_state()["icon"] == ""

        # Scroll does not apply to video blocks.
        with pytest.raises(ValueError):
            manager.scroll(block_id="vid", direction="down")
    finally:
        manager.close_all()

    restored = OverlayManager(root=tmp_path, persist=True)
    try:
        blocks = restored.list_blocks()
        assert any(b["id"] == "vid" and b["kind"] == "video" for b in blocks)
    finally:
        restored.close_all()


def test_overlay_preserves_physical_size_across_monitor_dpi(qapp, tmp_path: Path):
    from mydive.desktop.overlay import OverlayManager

    manager = OverlayManager(root=tmp_path)
    try:
        info = manager.show(kind="text", text="dpi", x=20, y=20, width=300, height=200)
        qapp.processEvents()
        window = manager._blocks[info["id"]]
        dpr = window._current_dpr()
        # Simulate starting on a 100% monitor with a 300x200 physical block.
        window._last_dpr = 1.0
        window._physical_size = (300, 200)
        window._dpi_guard = True
        window.resize(300, 200)
        window._dpi_guard = False
        window._handle_dpi_change(1.5)
        assert (window.width(), window.height()) == (200, 133)
        assert window._physical_size == (300, 200)
        # Moving back to 100% restores the same physical size (300x200).
        window._handle_dpi_change(1.0)
        assert (window.width(), window.height()) == (300, 200)
        # Repeated monitor moves at mixed DPI must not compound shrinking.
        for new_dpr in (1.25, 1.5, 1.0, 1.75, 1.25, 1.0):
            window._handle_dpi_change(new_dpr)
            phys_w = window.width() * new_dpr
            phys_h = window.height() * new_dpr
            assert abs(phys_w - 300) <= 2 and abs(phys_h - 200) <= 2, (new_dpr, window.size(), window._physical_size)
        window.resize(300, 200)
        window._physical_size = (300, 200)
        window._last_dpr = 1.0
        # A real user resize updates the remembered physical size for the current DPI.
        if abs(dpr - 1.0) < 0.001:
            window.resize(360, 240)
            qapp.processEvents()
            assert window._physical_size == (360, 240)
        # A runaway/oversized geometry is clamped to the screen dimensions.
        window.resize(20000, 20000)
        qapp.processEvents()
        max_w, max_h = window._max_logical_size()
        assert window.width() <= max_w and window.height() <= max_h
    finally:
        manager.close_all()


def test_overlay_drag_across_dpi_does_not_grow_or_shrink(qapp, tmp_path: Path):
    from PySide6.QtCore import QPoint

    from mydive.desktop.overlay import OverlayManager

    manager = OverlayManager(root=tmp_path)
    try:
        info = manager.show(kind="text", text="drag", x=20, y=20, width=300, height=200)
        qapp.processEvents()
        window = manager._blocks[info["id"]]
        window._last_dpr = 1.0
        window._physical_size = (300, 200)
        window._dpi_guard = True
        window.resize(300, 200)
        window._dpi_guard = False
        fake_dpr = {"value": 1.5}
        window._actual_dpr = lambda: fake_dpr["value"]  # type: ignore[method-assign]
        window._drag_offset = QPoint(20, 20)

        # Crossing to a 150% monitor: Qt may auto-resize or keep logical size; in
        # both cases the physical size must stay 300x200 (logical 200x133).
        window._sync_dpi_from_screen()
        assert (window.width(), window.height()) == (200, 133)
        assert window._physical_size == (300, 200)
        window.resize(300, 200)
        qapp.processEvents()
        assert (window.width(), window.height()) == (200, 133)
        assert window._physical_size == (300, 200)

        # Crossing to a 200% monitor, then back, must never grow or shrink it.
        fake_dpr["value"] = 2.0
        window._sync_dpi_from_screen()
        assert (window.width(), window.height()) == (150, 100)
        assert window._physical_size == (300, 200)
        window.resize(300, 200)
        qapp.processEvents()
        assert (window.width(), window.height()) == (150, 100)
        fake_dpr["value"] = 1.0
        window._sync_dpi_from_screen()
        assert (window.width(), window.height()) == (300, 200)
        assert window._physical_size == (300, 200)
        window._drag_offset = None
    finally:
        manager.close_all()


def test_overlay_restore_clamps_corrupted_huge_geometry(qapp, tmp_path: Path):
    import json

    from PySide6.QtGui import QGuiApplication

    from mydive.desktop.overlay import OverlayManager

    manager = OverlayManager(root=tmp_path, persist=True)
    try:
        manager.show(kind="text", text="safe", x=10, y=10, width=200, height=120)
    finally:
        manager.close_all()
    state_path = tmp_path / ".mydive" / "overlays.json"
    data = json.loads(state_path.read_text(encoding="utf-8"))
    data["blocks"][0]["width"] = 500000
    data["blocks"][0]["height"] = 500000
    data["blocks"][0]["x"] = 999999
    data["blocks"][0]["y"] = 999999
    state_path.write_text(json.dumps(data), encoding="utf-8")
    restored = OverlayManager(root=tmp_path, persist=True)
    try:
        blocks = restored.list_blocks()
        assert len(blocks) == 1
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.geometry()
            assert blocks[0]["width"] <= geo.width()
            assert blocks[0]["height"] <= geo.height()
    finally:
        restored.close_all()


def test_overlay_web_block_navigation_and_js(qapp, tmp_path: Path):
    from mydive.desktop.overlay import OverlayManager

    page1 = tmp_path / "one.html"
    page1.write_text(
        "<!doctype html><html><head><title>One</title></head><body><h1 id='title'>One</h1><input id='name' value=''><button id='ok'>OK</button></body></html>",
        encoding="utf-8",
    )
    page2 = tmp_path / "two.html"
    page2.write_text("<!doctype html><html><body><h1>Two</h1></body></html>", encoding="utf-8")
    manager = OverlayManager(root=tmp_path, persist=True)
    try:
        info = manager.show(
            kind="web",
            block_id="site",
            url=str(page1),
            width=500,
            height=400,
            x=80,
            y=80,
        )
        qapp.processEvents()
        assert info["kind"] == "web" and info["url"].startswith("file://")
        window = manager._blocks["site"]
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            qapp.processEvents()
            status_now = window.web_status()
            if status_now.get("web_title") == "One" and not status_now.get("loading"):
                break
            time.sleep(0.02)
        qapp.processEvents()
        tool = OverlayTool({"_overlay": manager})
        js = __import__("json").loads(tool.run(action="web", id="site", web_action="run_js", script="1 + 2").text)
        assert js["js_result"] == 3
        filled = __import__("json").loads(
            tool.run(action="web", id="site", web_action="fill", selector="#name", text="Павел").text
        )
        assert filled["js_result"]["ok"] is True
        value = __import__("json").loads(
            tool.run(action="web", id="site", web_action="run_js", script="document.querySelector('#name').value").text
        )
        assert value["js_result"] == "Павел"
        zoomed = __import__("json").loads(tool.run(action="web", id="site", web_action="zoom", zoom=1.5).text)
        assert abs(float(zoomed["zoom"]) - 1.5) < 0.01
        nav = __import__("json").loads(
            tool.run(action="web", id="site", web_action="navigate", url=str(page2)).text
        )
        assert nav["url"].endswith("two.html")
        assert nav["web_action"] == "navigate"
        status = __import__("json").loads(tool.run(action="web", id="site", web_action="status").text)
        assert "can_go_back" in status and "web_title" in status
    finally:
        manager.close_all()

    # Persistence of a web block restores its URL.
    restored = OverlayManager(root=tmp_path, persist=True)
    try:
        blocks = {b["id"]: b for b in restored.list_blocks()}
        assert "site" in blocks and blocks["site"]["kind"] == "web"
        assert blocks["site"]["url"].endswith("two.html") or "two.html" in blocks["site"]["url"]
    finally:
        restored.close_all()



def test_overlay_web_block_true_per_pixel_transparency(qapp, tmp_path: Path):
    import json

    from PySide6.QtCore import Qt

    from mydive.desktop.overlay import OverlayManager

    page = tmp_path / "transparent.html"
    page.write_text(
        "<!doctype html><html><head><style>html,body{background:transparent;margin:0}"
        ".card{width:120px;height:80px;background:#ff5500}</style></head>"
        "<body><div class='card'></div></body></html>",
        encoding="utf-8",
    )
    manager = OverlayManager(root=tmp_path, persist=True)
    try:
        info = manager.show(
            kind="web",
            block_id="glass",
            url=str(page),
            width=420,
            height=320,
            x=40,
            y=40,
            background="transparent",
            background_opacity=0,
            opacity=1.0,
            border=False,
            header=False,
            padding=0,
        )
        qapp.processEvents()
        window = manager._blocks["glass"]
        view = window._ensure_web_view()
        # Transparent block background/chrome automatically enables the real
        # QWebEngine per-pixel alpha background.
        assert info["web_transparent"] is True
        assert window.web_transparent() is True
        assert view.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground) is True
        assert view.testAttribute(Qt.WidgetAttribute.WA_NoSystemBackground) is True
        assert view.page().backgroundColor().alpha() == 0
        assert window._background.alpha() == 0

        # Explicit web_transparent=false can force an opaque page again.
        updated = manager.update(block_id="glass", web_transparent=False)
        qapp.processEvents()
        assert updated["web_transparent"] is False and window.web_transparent() is False
        assert view.page().backgroundColor().alpha() == 255
        assert view.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground) is False

        # Explicit true enables transparency even with a normal overlay background.
        tool = OverlayTool({"_overlay": manager})
        updated = json.loads(
            tool.run(
                action="update",
                id="glass",
                background="#11161f",
                background_opacity=1.0,
                web_transparent=True,
            ).text
        )
        qapp.processEvents()
        assert updated["web_transparent"] is True
        assert view.page().backgroundColor().alpha() == 0
        assert view.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground) is True
    finally:
        manager.close_all()

    restored = OverlayManager(root=tmp_path, persist=True)
    try:
        restored_win = restored._blocks["glass"]
        assert restored_win.web_transparent() is True
        restored_view = restored_win._ensure_web_view()
        assert restored_view.page().backgroundColor().alpha() == 0
        assert restored_view.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground) is True
    finally:
        restored.close_all()


def test_overlay_text_auto_height_and_corner_anchor(qapp, tmp_path: Path):
    import json

    from PySide6.QtGui import QGuiApplication

    from mydive.desktop.overlay import OverlayManager

    manager = OverlayManager(root=tmp_path)
    try:
        short = manager.show(kind="text", text="Короткая строка", width=320, auto_height=True)
        long_html = "<p>" + ("Длинный текст для автоподбора высоты блока. " * 12) + "</p>"
        long = manager.show(kind="text", html=long_html, width=320, auto_height=True)
        assert short["auto_height"] is True and short["height"] == short["actual_height"]
        assert long["height"] == long["actual_height"]
        assert long["height"] > short["height"] > 80 or long["height"] > short["height"]
        # Updating content while auto_height remains enabled refits height.
        updated = manager.update(block_id=long["id"], html="<p>Снова коротко</p>", auto_height=True)
        assert updated["actual_height"] <= long["height"]
        assert updated["width"] == 320

        screen = QGuiApplication.primaryScreen()
        geo = screen.availableGeometry()
        dpr = float(screen.devicePixelRatio()) if screen is not None else 1.0
        margin = 12
        top_left = manager.show(
            kind="text",
            text="Угол",
            width=200,
            height=100,
            anchor="top-left",
            monitor=1,
            margin=margin,
        )
        bottom_right = manager.show(
            kind="text",
            text="Угол 2",
            width=200,
            height=100,
            anchor="bottom-right",
            monitor=1,
            margin=margin,
        )
        assert top_left["anchor"] == "top-left" and top_left["monitor"] == 1 and top_left["margin"] == margin
        assert top_left["x"] == int(round(geo.x() * dpr + margin))
        assert top_left["y"] == int(round(geo.y() * dpr + margin))
        expected_right = int(round((geo.x() + geo.width()) * dpr - margin))
        expected_bottom = int(round((geo.y() + geo.height()) * dpr - margin))
        assert bottom_right["x"] + bottom_right["width"] == expected_right
        assert bottom_right["y"] + bottom_right["height"] == expected_bottom
        assert "actual_height" in json.loads(
            OverlayTool({"_overlay": manager}).run(action="get", id=bottom_right["id"]).text
        )
        try:
            manager.show(kind="text", text="bad", anchor="middle")
        except ValueError:
            pass
        else:
            raise AssertionError("invalid anchor must raise ValueError")
    finally:
        manager.close_all()



def test_overlay_transparent_background_and_zero_padding(qapp, tmp_path: Path):
    import json

    from PIL import Image

    from mydive.desktop.overlay import OverlayManager

    image_path = tmp_path / "transparent.png"
    Image.new("RGBA", (40, 30), (255, 0, 0, 255)).save(image_path)
    manager = OverlayManager(root=tmp_path, persist=True)
    try:
        info = manager.show(
            kind="image",
            block_id="clean",
            image_path=str(image_path),
            x=10,
            y=20,
            width=160,
            height=120,
            background="transparent",
            background_opacity=0,
            opacity=1.0,
            padding=0,
            border=False,
            header=False,
            grip=False,
        )
        qapp.processEvents()
        window = manager._blocks["clean"]
        assert info["background"] == "transparent"
        assert info["background_opacity"] == 0.0 and window.background_opacity() == 0.0
        assert info["opacity"] == 1.0 and info["padding"] == 0 and info["grip"] is False
        assert window._background.alpha() == 0
        assert window._content_margins() == (0, 0, 160, 120)
        assert window._view.geometry().getRect() == (0, 0, 160, 120)
        assert window._view.document().documentMargin() == 0
        assert window._show_grip is False
        # Whole-block opacity and background opacity are independent.
        manager.update(block_id="clean", background="rgba(0,0,0,0)", background_opacity=0.0, opacity=0.8)
        assert abs(window.opacity() - 0.8) < 0.001 and window.background_opacity() == 0.0
        assert window._background.alpha() == 0
        # Transparent background with visible header/border remains possible if requested.
        manager.update(block_id="clean", background="#112233", background_opacity=0.5, opacity=1.0, border=True, header=True, grip=True, padding=4)
        assert window.background_opacity() == 0.5 and window.padding() == 4 and window.show_grip() is True
        assert window._content_margins() == (2, 24, 156, 94)
        assert window._view.document().documentMargin() == 4
    finally:
        manager.close_all()
    state = json.loads((tmp_path / ".mydive" / "overlays.json").read_text(encoding="utf-8"))
    entry = state["blocks"][0]
    assert entry["background_opacity"] == 0.5 and entry["padding"] == 4 and entry["grip"] is True
    restored = OverlayManager(root=tmp_path, persist=True)
    try:
        restored_win = restored._blocks["clean"]
        assert restored_win.background_opacity() == 0.5
        assert restored_win.padding() == 4 and restored_win.show_grip() is True
    finally:
        restored.close_all()


def test_overlay_default_padding_is_4(qapp, tmp_path: Path):
    from mydive.desktop.overlay import OverlayManager

    manager = OverlayManager(root=tmp_path)
    try:
        info = manager.show(kind="text", text="hello", width=240)
        assert info["padding"] == 4
        window = manager._blocks[info["id"]]
        assert window.padding() == 4
        assert window._view.document().documentMargin() == 4
    finally:
        manager.close_all()


def test_overlay_update_preserves_user_geometry_and_clears_anchor(qapp, tmp_path: Path):
    from mydive.desktop.overlay import OverlayManager

    manager = OverlayManager(root=tmp_path)
    try:
        info = manager.show(
            kind="text",
            block_id="hint",
            text="old",
            x=100,
            y=100,
            width=300,
            height=160,
            anchor="top-right",
            monitor=1,
            margin=20,
            auto_height=False,
        )
        assert info["anchor"] == "top-right"
        window = manager._blocks["hint"]
        # Simulate the user dragging/resizing the block (physical screen pixels).
        manager._set_physical_geometry(window, 40, 50, 260, 130)
        window._last_interaction_moved = True
        window.geometry_changed.emit()
        qapp.processEvents()
        assert window.anchor() == ""
        updated = manager.update(block_id="hint", html="<b>new content</b>")
        assert (updated["x"], updated["y"], updated["width"], updated["height"]) == (40, 50, 260, 130)
        assert updated["anchor"] == ""
        # Further content-only updates keep the user's geometry too.
        updated2 = manager.update(block_id="hint", text="newer")
        assert (updated2["x"], updated2["y"], updated2["width"], updated2["height"]) == (40, 50, 260, 130)
    finally:
        manager.close_all()


def test_overlay_web_block_falls_back_to_static_html_without_webengine(qapp, tmp_path: Path, monkeypatch):
    from mydive.desktop import overlay as overlay_mod
    from mydive.desktop.overlay import OverlayManager

    page1 = tmp_path / "one.html"
    page2 = tmp_path / "two.html"
    page1.write_text("<html><body><h1>Fallback One</h1></body></html>", encoding="utf-8")
    page2.write_text("<html><body><h1>Fallback Two</h1></body></html>", encoding="utf-8")

    def fake_web_view(self):
        self._web_fallback = True
        self._web_error = "QtWebEngine недоступен (тест)"
        return None

    monkeypatch.setattr(overlay_mod.OverlayWindow, "_ensure_web_view", fake_web_view)
    manager = OverlayManager(root=tmp_path)
    try:
        info = manager.show(kind="web", block_id="site", url=str(page1), width=320, height=200)
        qapp.processEvents()
        window = manager._blocks["site"]
        assert window._web_fallback is True
        assert "недоступен" in info["web_error"]
        assert window.kind == "web"
        assert "Fallback One" in window._view.toPlainText()
        nav = manager.web_control(block_id="site", web_action="navigate", url=str(page2))
        assert nav["web_action"] == "navigate"
        assert "Fallback Two" in window._view.toPlainText()
        try:
            manager.web_control(block_id="site", web_action="run_js", script="1+1")
        except RuntimeError as exc:
            assert "QtWebEngine" in str(exc)
        else:
            raise AssertionError("run_js must fail clearly in static fallback mode")
    finally:
        manager.close_all()
