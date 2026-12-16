"""Browser automation tool backed by Playwright and an installed Chrome/Edge browser."""

from __future__ import annotations

import os
import webbrowser
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

from .base import ImageAttachment, Tool, ToolResult

YOUTUBE_LIKE_SELECTORS = [
    "like-button-view-model button",
    "ytd-toggle-button-renderer button[aria-label*='Like']",
    "button[aria-label*='Like']",
    "button[aria-label*='Нравится']",
    "button[aria-label*='лайк']",
]

YOUTUBE_EXTRACT_JS = """() => {
  const out = [];
  const seen = new Map();
  const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
  const looksBad = (t) => !t || t.length < 2 || /^(\\d+:)+\\d+$/.test(t) || /now playing|сейчас (играет|воспроизводится)/i.test(t);
  for (const a of document.querySelectorAll('a[href*="/watch?v="]')) {
    const href = a.href.split('&')[0];
    if (seen.has(href)) continue;
    const container = a.closest('ytd-video-renderer, yt-lockup-view-model, ytd-rich-item-renderer, ytd-grid-video-renderer');
    const candidates = [a.getAttribute('title')];
    if (container) {
      const tEl = container.querySelector('#video-title, #video-title-link, h3 a, .yt-lockup-metadata-view-model__title');
      if (tEl) {
        candidates.push(tEl.getAttribute('title'));
        candidates.push(tEl.innerText);
      }
    }
    candidates.push(a.getAttribute('aria-label'));
    if (!a.closest('ytd-thumbnail')) candidates.push(a.innerText);
    let title = '';
    for (const c of candidates) {
      const t = clean(c);
      if (!looksBad(t)) { title = t.slice(0, 140); break; }
    }
    if (!title) continue;
    seen.set(href, out.length);
    out.push({title, href});
    if (out.length >= 8) break;
  }
  return out;
}"""

YOUTUBE_CHANNEL_JS = """() => {
  const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
  for (const sel of ['ytd-channel-renderer a#channel-thumbnail', 'ytd-channel-renderer a.yt-simple-endpoint', 'a[href^="/@"][href*="/videos"]']) {
    for (const a of document.querySelectorAll(sel)) {
      const label = clean(a.getAttribute('title') || a.getAttribute('aria-label') || a.innerText || a.getAttribute('href'));
      const href = a.href;
      if (href && (href.includes('/@') || href.includes('/channel/') || href.includes('/c/') || href.includes('/user/'))) {
        return {name: label || href, href: href};
      }
    }
  }
  return null;
}"""


class BrowserTool(Tool):
    name = "browser"
    description = (
        "Web automation with MyDive's OWN browser (Playwright, persistent profile, hidden by default via "
        "the «Скрытый браузер» menu option). Use this hidden browser for background web tasks where you "
        "just need information or automation (search, look up weather/news, read page text, fill forms, "
        "page screenshots). When the user asks to OPEN/SHOW/PLAY something for them (e.g. 'открой ютуб', "
        "'включи сайт/видео/музыку'), use action='open_visible'(url) to open it in the user's own visible "
        "default browser, or use youtube_play/youtube_latest which open the resulting video in the user's "
        "visible browser automatically. "
        "Actions: open(url) navigates MyDive's browser, open_visible(url) opens the user's visible browser, "
        "youtube_search(query) -> numbered results, youtube_play(index=1) opens the video in the user's "
        "visible browser, youtube_latest(query) finds and opens the newest channel video visibly, "
        "like() toggles the YouTube like on the current video (checks it is not already liked), "
        "text(), click(selector or text), fill(selector, value, press_enter), press(key), "
        "page_screenshot(), close() closes the current tab, close_browser() closes MyDive's browser."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "open",
                    "open_visible",
                    "youtube_search",
                    "youtube_play",
                    "youtube_latest",
                    "like",
                    "text",
                    "click",
                    "fill",
                    "press",
                    "page_screenshot",
                    "close",
                    "close_browser",
                ],
                "description": "Browser action to perform.",
            },
            "url": {"type": "string", "description": "URL for action='open'."},
            "query": {"type": "string", "description": "Search query / channel name for youtube_search and youtube_latest."},
            "index": {"type": "integer", "description": "1-based result index for action='youtube_play' (default 1)."},
            "selector": {"type": "string", "description": "CSS selector for click/fill."},
            "text": {"type": "string", "description": "Visible text to click for action='click'."},
            "value": {"type": "string", "description": "Text value for action='fill'."},
            "key": {"type": "string", "description": "Key name for action='press' (e.g. Enter, PageDown)."},
            "press_enter": {"type": "boolean", "description": "Press Enter after fill (action='fill')."},
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self.options = dict(options or {})
        root = Path(str(self.options.get("_root", "."))).expanduser()
        profile = Path(str(self.options.get("profile_dir", ".mydive/browser-profile"))).expanduser()
        if not profile.is_absolute():
            profile = root / profile
        self.profile_dir = profile
        self.headless = bool(self.options.get("headless", True))
        opener = self.options.get("_open_browser")
        self._open_browser = opener if callable(opener) else None
        self.channel = str(self.options.get("channel", "") or "").strip()
        self.timeout_ms = int(self.options.get("timeout_ms", 30000))
        self.slow_mo_ms = int(self.options.get("slow_mo_ms", 0))
        self._pw: Any = None
        self._context: Any = None
        self._last_results: list[dict[str, str]] = []

    # --- lifecycle ------------------------------------------------------
    def _pick_channel(self) -> str:
        if self.channel:
            return self.channel
        local = os.environ.get("LOCALAPPDATA", "")
        candidates = [
            ("chrome", r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            ("chrome", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
            ("chrome", os.path.join(local, r"Google\Chrome\Application\chrome.exe") if local else ""),
            ("msedge", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
            ("msedge", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        ]
        for channel, exe in candidates:
            if exe and os.path.isfile(exe):
                return channel
        return ""

    def _ensure_page(self):
        if self._context is not None:
            try:
                pages = [p for p in self._context.pages if not p.is_closed()]
                if pages:
                    return pages[-1]
                return self._context.new_page()
            except Exception:  # noqa: BLE001 - context died; restart below
                self._reset()

        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise RuntimeError("playwright is not installed. Run: uv sync --extra browser") from exc

        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._pw = sync_playwright().start()
        kwargs: dict[str, Any] = {
            "user_data_dir": str(self.profile_dir),
            "headless": self.headless,
            "no_viewport": True,
            "args": ["--mute-audio"] if self.headless else ["--start-maximized"],
        }
        channel = self._pick_channel()
        if channel:
            kwargs["channel"] = channel
        if self.slow_mo_ms > 0:
            kwargs["slow_mo"] = self.slow_mo_ms
        try:
            self._context = self._pw.chromium.launch_persistent_context(**kwargs)
        except Exception:
            self._reset()
            raise
        pages = [p for p in self._context.pages if not p.is_closed()]
        return pages[-1] if pages else self._context.new_page()

    def _reset(self) -> None:
        context, pw = self._context, self._pw
        self._context = None
        self._pw = None
        if context is not None:
            try:
                context.close()
            except Exception:  # noqa: BLE001
                pass
        if pw is not None:
            try:
                pw.stop()
            except Exception:  # noqa: BLE001
                pass

    def close(self) -> None:
        self._reset()

    def cancel(self) -> None:
        try:
            self._reset()
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _norm_url(url: str) -> str:
        url = str(url or "").strip()
        if not url:
            raise ValueError("url is required for action='open'")
        if not url.lower().startswith(("http://", "https://")):
            url = "https://" + url
        return url

    def _open_user_browser(self, url: str) -> bool:
        """Open a URL in the user's own default browser, visibly."""
        target = self._norm_url(url)
        try:
            if self._open_browser is not None:
                result = self._open_browser(target)
                return result is not False
            result = webbrowser.open(target, new=2)
            if result is False:
                try:
                    os.startfile(target)  # type: ignore[attr-defined]
                    return True
                except Exception:  # noqa: BLE001
                    return False
            return True
        except Exception:  # noqa: BLE001
            return False

    # --- actions --------------------------------------------------------
    def _dismiss_youtube_consent(self, page: Any) -> None:
        for text in ("Принять все", "Accept all", "Reject all", "Отклонить все"):
            try:
                locator = page.get_by_role("button", name=text)
                if locator.count() > 0:
                    locator.first.click(timeout=1000)
                    page.wait_for_timeout(300)
                    return
            except Exception:  # noqa: BLE001
                pass

    def _youtube_search(self, query: str) -> ToolResult:
        query = str(query or "").strip()
        if not query:
            raise ValueError("query is required for action='youtube_search'")
        page = self._ensure_page()
        url = "https://www.youtube.com/results?search_query=" + quote_plus(query)
        page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
        self._dismiss_youtube_consent(page)
        try:
            page.wait_for_selector('a[href*="/watch?v="]', timeout=8000)
        except Exception:  # noqa: BLE001 - results may still be empty/slow
            pass
        page.wait_for_timeout(500)
        raw = page.evaluate(YOUTUBE_EXTRACT_JS)
        results: list[dict[str, str]] = []
        for item in raw or []:
            if isinstance(item, dict) and item.get("href") and item.get("title"):
                results.append({"title": str(item["title"]), "href": str(item["href"])})
        self._last_results = results
        if not results:
            return ToolResult(
                text=(
                    "No YouTube results were found. The page may not have loaded, a consent "
                    "dialog may be blocking it, or the network is unavailable. Current page: "
                    f"{page.title()} ({page.url})"
                )
            )
        lines = [f"YouTube results for '{query}':"]
        for idx, item in enumerate(results, start=1):
            lines.append(f"{idx}. {item['title']} — {item['href']}")
        lines.append("Use youtube_play with index to open a result.")
        return ToolResult(text="\n".join(lines))

    def _youtube_play(self, index: int) -> ToolResult:
        if not self._last_results:
            raise RuntimeError("No stored search results. Call browser action='youtube_search' first.")
        try:
            idx = int(index or 1)
        except (TypeError, ValueError) as exc:
            raise ValueError("index must be an integer") from exc
        if idx < 1 or idx > len(self._last_results):
            raise ValueError(f"index {idx} is out of range (1..{len(self._last_results)})")
        chosen = self._last_results[idx - 1]
        page = self._ensure_page()
        page.goto(chosen["href"], wait_until="domcontentloaded", timeout=self.timeout_ms)
        self._dismiss_youtube_consent(page)
        try:
            page.wait_for_selector("video", timeout=10000)
        except Exception:  # noqa: BLE001
            pass
        title = ""
        try:
            title = page.title()
        except Exception:  # noqa: BLE001
            pass
        opened_visible = self._open_user_browser(chosen["href"])
        visible_note = (
            "Opened in the user's visible browser."
            if opened_visible
            else "Could not launch the user's visible browser; use open_visible with this URL."
        )
        return ToolResult(
            text=(
                f"Opened YouTube video: {chosen['title']}\nurl: {chosen['href']}\n"
                f"page title: {title or '(unknown)'}\n{visible_note}"
            )
        )

    def _youtube_latest(self, query: str) -> ToolResult:
        query = str(query or "").strip()
        if not query:
            raise ValueError("query is required for action='youtube_latest'")
        page = self._ensure_page()
        url = "https://www.youtube.com/results?search_query=" + quote_plus(query)
        page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
        self._dismiss_youtube_consent(page)
        try:
            page.wait_for_selector('a[href*="/watch?v="]', timeout=8000)
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(800)
        channel = None
        try:
            channel = page.evaluate(YOUTUBE_CHANNEL_JS)
        except Exception:  # noqa: BLE001
            channel = None
        source = "channel videos page"
        if isinstance(channel, dict) and channel.get("href"):
            channel_url = str(channel["href"]).split("?")[0].rstrip("/")
            for suffix in ("/videos", "/shorts", "/live", "/playlists", "/podcasts", "/featured", "/about", "/community"):
                if channel_url.endswith(suffix):
                    channel_url = channel_url[: -len(suffix)]
            channel_url += "/videos"
            page.goto(channel_url, wait_until="domcontentloaded", timeout=self.timeout_ms)
            self._dismiss_youtube_consent(page)
            try:
                page.wait_for_selector('a[href*="/watch?v="]', timeout=10000)
            except Exception:  # noqa: BLE001
                pass
            page.wait_for_timeout(1000)
            raw = page.evaluate(YOUTUBE_EXTRACT_JS) or []
        else:
            source = "top search results"
            raw = page.evaluate(YOUTUBE_EXTRACT_JS) or []
        results: list[dict[str, str]] = []
        for item in raw:
            if isinstance(item, dict) and item.get("href") and item.get("title"):
                results.append({"title": str(item["title"]), "href": str(item["href"])})
        if not results:
            return ToolResult(
                text=(
                    f"Could not find a video for '{query}' on YouTube "
                    f"(channel page: {channel_url if isinstance(channel, dict) else 'not found'})."
                ),
                is_error=True,
            )
        self._last_results = results
        chosen = results[0]
        page.goto(chosen["href"], wait_until="domcontentloaded", timeout=self.timeout_ms)
        self._dismiss_youtube_consent(page)
        try:
            page.wait_for_selector("video", timeout=10000)
        except Exception:  # noqa: BLE001
            pass
        try:
            title = page.title()
        except Exception:  # noqa: BLE001
            title = ""
        channel_name = ""
        if isinstance(channel, dict):
            channel_name = str(channel.get("name") or "")
        opened_visible = self._open_user_browser(chosen["href"])
        visible_note = (
            "Opened in the user's visible browser."
            if opened_visible
            else "Could not launch the user's visible browser; use open_visible with this URL."
        )
        return ToolResult(
            text=(
                f"Opened the newest video for '{query}' from {source}"
                + (f" (channel: {channel_name})" if channel_name else "")
                + f": {chosen['title']}\nurl: {chosen['href']}\n"
                + f"page title: {title or '(unknown)'}\n{visible_note}"
            )
        )

    def _like(self) -> ToolResult:
        page = self._ensure_page()
        locator = None
        for selector in YOUTUBE_LIKE_SELECTORS:
            try:
                candidate = page.locator(selector)
                if candidate.count() > 0:
                    locator = candidate.first
                    break
            except Exception:  # noqa: BLE001
                continue
        if locator is None:
            return ToolResult(
                text=(
                    "Could not find a YouTube like button on the current page. Make sure a video "
                    "watch page is open (youtube_search + youtube_play)."
                ),
                is_error=True,
            )
        before_pressed = locator.get_attribute("aria-pressed")
        before_label = locator.get_attribute("aria-label") or locator.get_attribute("title") or ""
        if str(before_pressed).lower() == "true":
            return ToolResult(text="The video is already liked (aria-pressed=true); no click performed.")
        locator.click(timeout=5000)
        page.wait_for_timeout(600)
        after_pressed = locator.get_attribute("aria-pressed")
        after_label = locator.get_attribute("aria-label") or locator.get_attribute("title") or ""
        liked = str(after_pressed).lower() == "true"
        if liked:
            return ToolResult(text="Like clicked and confirmed (aria-pressed=true).")
        return ToolResult(
            text=(
                "Clicked the like button, but the pressed state was not confirmed "
                f"(before: aria-pressed={before_pressed}, label='{before_label}'; "
                f"after: aria-pressed={after_pressed}, label='{after_label}'). "
                "YouTube may require sign-in in the browser profile."
            )
        )

    def _click(self, selector: str | None, text: str | None) -> ToolResult:
        page = self._ensure_page()
        if selector:
            page.locator(str(selector)).first.click(timeout=5000)
        elif text:
            page.get_by_text(str(text), exact=False).first.click(timeout=5000)
        else:
            raise ValueError("selector or text is required for action='click'")
        page.wait_for_timeout(300)
        return ToolResult(text=f"Clicked. Current page: {page.title()} ({page.url})")

    def _fill(self, selector: str | None, value: Any, press_enter: bool) -> ToolResult:
        if not selector:
            raise ValueError("selector is required for action='fill'")
        page = self._ensure_page()
        locator = page.locator(str(selector)).first
        locator.fill("" if value is None else str(value), timeout=5000)
        if press_enter:
            locator.press("Enter")
            page.wait_for_timeout(300)
        return ToolResult(text=f"Filled {selector}. Current page: {page.title()} ({page.url})")

    def run(self, action: str, **kwargs: Any) -> ToolResult:
        action = str(action).lower()
        if action == "open":
            url = self._norm_url(kwargs.get("url"))
            page = self._ensure_page()
            page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
            try:
                page.wait_for_load_state("domcontentloaded", timeout=5000)
            except Exception:  # noqa: BLE001
                pass
            return ToolResult(text=f"Opened {url}\npage title: {page.title()}\nurl: {page.url}")
        if action == "open_visible":
            url = self._norm_url(kwargs.get("url"))
            if not self._open_user_browser(url):
                return ToolResult(
                    text=f"Could not open {url} in the user's visible browser.",
                    is_error=True,
                )
            return ToolResult(text=f"Opened {url} in the user's visible browser.")
        if action == "youtube_search":
            return self._youtube_search(str(kwargs.get("query", "")))
        if action == "youtube_play":
            return self._youtube_play(kwargs.get("index", 1))
        if action == "youtube_latest":
            return self._youtube_latest(str(kwargs.get("query", "")))
        if action == "like":
            return self._like()
        if action == "text":
            page = self._ensure_page()
            try:
                body = page.inner_text("body")
            except Exception:  # noqa: BLE001
                body = ""
            body = " ".join(str(body).split())
            return ToolResult(
                text=f"Title: {page.title()}\nURL: {page.url}\nText:\n{body[:4000]}"
            )
        if action == "click":
            return self._click(kwargs.get("selector"), kwargs.get("text"))
        if action == "fill":
            return self._fill(kwargs.get("selector"), kwargs.get("value"), bool(kwargs.get("press_enter", False)))
        if action == "press":
            page = self._ensure_page()
            key = kwargs.get("key")
            if not key:
                raise ValueError("key is required for action='press'")
            page.keyboard.press(str(key))
            return ToolResult(text=f"Pressed {key}.")
        if action == "page_screenshot":
            page = self._ensure_page()
            data = page.screenshot(type="jpeg", quality=80)
            return ToolResult(
                text=f"Page screenshot: {page.title()} ({page.url})",
                images=[ImageAttachment(data=data, mime="image/jpeg", label="page")],
            )
        if action == "close":
            page = self._ensure_page()
            try:
                title = page.title()
            except Exception:  # noqa: BLE001
                title = ""
            page.close()
            return ToolResult(text=f"Closed current tab ({title or 'page'}).")
        if action == "close_browser":
            self._reset()
            return ToolResult(text="Browser closed.")
        raise ValueError(f"Unsupported browser action: {action}")
