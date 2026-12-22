"""Browser automation: MyDive's own Playwright browser and the user's Chrome via a bridge extension."""

from __future__ import annotations

import base64
import json
import os
import queue
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

from ..temp_paths import make_temp_file
from .base import ImageAttachment, Tool, ToolResult
from .browser_bridge import (
    DEFAULT_BRIDGE_PORT,
    extension_missing_message,
    ensure_extension_dir,
    get_bridge_server,
    open_extension_install_helper,
)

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

def _is_playwright_connection_error(exc: BaseException) -> bool:
    """Return True when Playwright's driver/browser connection died and can be relaunched."""
    text = f"{type(exc).__name__}: {exc}".lower()
    markers = (
        "playwright connection closed",
        "targetclosederror",
        "target closed",
        "browser has been closed",
        "target page, context or browser has been closed",
        "connection closed while reading from the driver",
        "event loop is closed",
        "greenlet",
        "pipe closed",
    )
    return any(marker in text for marker in markers)


_KEY_DEFS: dict[str, tuple[str, str, int, str]] = {
    "Enter": ("Enter", "Enter", 13, "\r"),
    "Tab": ("Tab", "Tab", 9, ""),
    "Escape": ("Escape", "Escape", 27, ""),
    "Backspace": ("Backspace", "Backspace", 8, ""),
    "Delete": ("Delete", "Delete", 46, ""),
    "ArrowDown": ("ArrowDown", "ArrowDown", 40, ""),
    "ArrowUp": ("ArrowUp", "ArrowUp", 38, ""),
    "ArrowLeft": ("ArrowLeft", "ArrowLeft", 37, ""),
    "ArrowRight": ("ArrowRight", "ArrowRight", 39, ""),
    "PageDown": ("PageDown", "PageDown", 34, ""),
    "PageUp": ("PageUp", "PageUp", 33, ""),
    "Home": ("Home", "Home", 36, ""),
    "End": ("End", "End", 35, ""),
    "Space": (" ", "Space", 32, " "),
}


class BrowserTool(Tool):
    name = "browser"
    description = (
        "Browse the web. Default target='own' uses MyDive's OWN Playwright browser (persistent profile, "
        "hidden headless with muted audio by default via the «Скрытый браузер» menu option). Use target='own' "
        "for ALL background research/information tasks (weather, news, search, reading page text, screenshots); "
        "never switch to target='user' just because the hidden browser reported an error. Use target='user' ONLY "
        "when the user explicitly asks to see something in their own browser or needs their logged-in Chrome "
        "profile through the MyDive Browser Bridge extension. User open reuses the active tab unless new_tab=true "
        "(open_visible opens a new tab); batch_text uses one tab sequentially and closes it by default. If the "
        "extension is not installed or connected, the tool returns setup instructions; offer to install/link it "
        "and use action='install_extension' to open the extension folder and chrome://extensions. "
        "Actions: open(url) navigates/opens page, open_visible(url) opens a new tab in the user's browser, "
        "youtube_search(query) -> numbered results, youtube_play(index=1), youtube_latest(query), "
        "like() checks/toggles the YouTube like on the current page (never unlikes), text(), "
        "click(selector or text), fill(selector, value, press_enter), press(key), page_screenshot(), "
        "tabs(tab_action='list'|'new'|'switch'|'close', url?, tab_id?, index?, title?) manages browser tabs, "
        "print_pdf(output_path?) prints the current page to PDF (default temp path), "
        "batch_text(urls=[...], close_tabs?) reuses one tab sequentially for all URLs and collects title+url+text, "
        "close() closes the current tab, close_browser() closes MyDive's browser or detaches from the user's, "
        "install_extension() opens extension install helper."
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
                    "tabs",
                    "print_pdf",
                    "batch_text",
                    "close",
                    "close_browser",
                    "install_extension",
                ],
                "description": "Browser action to perform.",
            },
            "target": {
                "type": "string",
                "enum": ["own", "user"],
                "description": "'own' (default) = MyDive's hidden Playwright browser; 'user' = user's open Chrome with their profile via extension bridge.",
            },
            "url": {"type": "string", "description": "URL for action='open' / 'open_visible'."},
            "new_tab": {
                "type": "boolean",
                "description": "For target='user' action='open': create a new tab (default false = reuse active tab); open_visible always opens a new tab.",
            },
            "query": {"type": "string", "description": "Search query / channel name for youtube_search and youtube_latest."},
            "index": {"type": "integer", "description": "1-based result index for action='youtube_play' (default 1)."},
            "selector": {"type": "string", "description": "CSS selector for click/fill."},
            "text": {"type": "string", "description": "Visible text to click for action='click'."},
            "value": {"type": "string", "description": "Text value for action='fill'."},
            "key": {"type": "string", "description": "Key name for action='press' (e.g. Enter, PageDown)."},
            "press_enter": {"type": "boolean", "description": "Press Enter after fill (action='fill')."},
            "tab_action": {
                "type": "string",
                "enum": ["list", "new", "switch", "close"],
                "description": "Tab operation for action='tabs'.",
            },
            "tab_id": {"type": "string", "description": "Tab id for tabs switch/close."},
            "title": {"type": "string", "description": "Tab title substring for tabs switch/close."},
            "urls": {
                "type": "array",
                "items": {"type": "string"},
                "description": "List of URLs for batch_text.",
            },
            "output_path": {"type": "string", "description": "PDF path for print_pdf (default temporary file)."},
            "close_tabs": {"type": "boolean", "description": "For batch_text: close the single scratch tab after collecting pages (default true; false keeps just that one tab)."},
            "max_chars": {"type": "integer", "description": "Max characters of page text per URL for batch_text (default 4000)."},
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self.options = dict(options or {})
        self.root = Path(str(self.options.get("_root", "."))).expanduser()
        profile = Path(str(self.options.get("profile_dir", ".mydive/browser-profile"))).expanduser()
        if not profile.is_absolute():
            profile = self.root / profile
        self.profile_dir = profile
        self.headless = bool(self.options.get("headless", True))
        self.channel = str(self.options.get("channel", "") or "").strip()
        self.timeout_ms = int(self.options.get("timeout_ms", 30000))
        self.slow_mo_ms = int(self.options.get("slow_mo_ms", 0))
        self.bridge_port = int(self.options.get("bridge_port", DEFAULT_BRIDGE_PORT))
        self._bridge = self.options.get("_bridge")
        self._install_offer_opened = False
        self._user_used = False
        self._pw: Any = None
        self._context: Any = None
        self._active_page: Any = None
        self._last_results: list[dict[str, str]] = []
        self._user_last_results: list[dict[str, str]] = []
        self._temp_profile_dir: Path | None = None
        self._owned_user_tabs: set[int] = set()
        self._profile_fallback_logged = False
        self._worker_thread: threading.Thread | None = None
        self._worker_queue: queue.Queue[Any] = queue.Queue()
        self._worker_lock = threading.Lock()

    # --- dedicated Playwright owner thread ------------------------------
    def _worker_loop(self) -> None:
        while True:
            item = self._worker_queue.get()
            if item is None:
                break
            fn, args, kwargs, event, holder = item
            try:
                holder["result"] = fn(*args, **kwargs)
            except BaseException as exc:  # noqa: BLE001 - propagate to caller thread
                holder["error"] = exc
            finally:
                event.set()

    def _ensure_worker(self) -> None:
        with self._worker_lock:
            if self._worker_thread is not None and self._worker_thread.is_alive():
                return
            thread = threading.Thread(
                target=self._worker_loop,
                daemon=True,
                name="mydive-browser-owner",
            )
            self._worker_thread = thread
            thread.start()

    def _submit_own(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        """Run a Playwright operation on the one thread that owns Playwright objects."""
        self._ensure_worker()
        event = threading.Event()
        holder: dict[str, Any] = {}
        self._worker_queue.put((fn, args, kwargs, event, holder))
        event.wait()
        if "error" in holder:
            raise holder["error"]
        return holder.get("result")

    # --- own browser (Playwright, hidden by default) --------------------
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

    def _launch_persistent(self, profile_dir: Path) -> Any:
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        kwargs: dict[str, Any] = {
            "user_data_dir": str(profile_dir),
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
            return self._pw.chromium.launch_persistent_context(**kwargs)
        except Exception:
            try:
                if self._pw is not None:
                    self._pw.stop()
            except Exception:  # noqa: BLE001
                pass
            self._pw = None
            raise

    def _new_temp_profile_dir(self) -> Path:
        path = Path(tempfile.mkdtemp(prefix="mydive-browser-profile-"))
        self._temp_profile_dir = path
        return path

    def _ensure_page(self):
        if self._context is not None:
            try:
                pages = [p for p in self._context.pages if not p.is_closed()]
                if self._active_page is not None and any(p is self._active_page for p in pages):
                    return self._active_page
                if pages:
                    self._active_page = pages[-1]
                    return pages[-1]
                page = self._context.new_page()
                self._active_page = page
                return page
            except Exception:  # noqa: BLE001 - context died; restart below
                self._reset()

        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise RuntimeError("playwright is not installed. Run: uv sync --extra browser") from exc

        self.profile_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._context = self._launch_persistent(self.profile_dir)
        except Exception as first_exc:  # noqa: BLE001
            # The configured profile can be locked by another MyDive browser
            # worker thread/session (or corrupted). Background work must still
            # run in the hidden browser, so retry with an isolated temporary
            # profile instead of failing and falling back to the user's browser.
            if not self._profile_fallback_logged:
                print(
                    f"[browser] hidden browser profile unavailable "
                    f"({type(first_exc).__name__}: {str(first_exc).splitlines()[0][:160]}); "
                    "using an isolated temporary profile",
                    file=sys.stderr,
                    flush=True,
                )
                self._profile_fallback_logged = True
            self._reset(keep_temp=True)
            temp_dir = self._new_temp_profile_dir()
            try:
                self._context = self._launch_persistent(temp_dir)
            except Exception as second_exc:  # noqa: BLE001
                self._reset()
                raise RuntimeError(
                    f"could not launch hidden browser: {type(second_exc).__name__}: {second_exc}"
                ) from second_exc
        try:
            pages = [p for p in self._context.pages if not p.is_closed()]
            page = pages[-1] if pages else self._context.new_page()
            self._active_page = page
            return page
        except Exception:  # noqa: BLE001
            self._reset()
            raise

    def _reset(self, *, keep_temp: bool = False) -> None:
        context, pw = self._context, self._pw
        self._context = None
        self._pw = None
        self._active_page = None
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
        if not keep_temp and self._temp_profile_dir is not None:
            temp_dir = self._temp_profile_dir
            self._temp_profile_dir = None
            try:
                shutil.rmtree(temp_dir, ignore_errors=True)
            except Exception:  # noqa: BLE001
                pass

    def release_browser(self) -> None:
        """Close our own browser (freeing its profile lock) but keep the tool reusable."""
        try:
            if self._worker_thread is not None and self._worker_thread.is_alive():
                self._submit_own(self._reset)
            else:
                self._reset()
        except Exception:  # noqa: BLE001
            try:
                self._reset()
            except Exception:  # noqa: BLE001
                pass
        if self._user_used:
            bridge = self._bridge
            try:
                if bridge is not None and self._bridge_is_connected(bridge):
                    bridge.run_command("detach_all", {}, timeout=2.0)
            except Exception:  # noqa: BLE001
                pass
            self._user_used = False

    def close(self) -> None:
        try:
            if self._worker_thread is not None and self._worker_thread.is_alive():
                try:
                    self._submit_own(self._reset)
                except Exception:  # noqa: BLE001
                    pass
                self._worker_queue.put(None)
                self._worker_thread.join(timeout=2.0)
                self._worker_thread = None
            else:
                self._reset()
        except Exception:  # noqa: BLE001
            pass
        if self._user_used:
            bridge = self._bridge
            try:
                if bridge is not None and self._bridge_is_connected(bridge):
                    bridge.run_command("detach_all", {}, timeout=2.0)
            except Exception:  # noqa: BLE001
                pass
            self._user_used = False
        self._owned_user_tabs.clear()

    def cancel(self) -> None:
        # Playwright sync objects are thread-affine: queue the reset on the owner
        # thread instead of closing them from the cancelling thread.
        try:
            if self._worker_thread is not None and self._worker_thread.is_alive():
                event = threading.Event()
                holder: dict[str, Any] = {}
                self._worker_queue.put((self._reset, (), {}, event, holder))
            else:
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

    # --- own browser actions -------------------------------------------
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
        return ToolResult(
            text=(
                f"Opened YouTube video: {chosen['title']}\nurl: {chosen['href']}\npage title: {title or '(unknown)'}"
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
        return ToolResult(
            text=(
                f"Opened the newest video for '{query}' from {source}"
                + (f" (channel: {channel_name})" if channel_name else "")
                + f": {chosen['title']}\nurl: {chosen['href']}\npage title: {title or '(unknown)'}"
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

    def _run_own(self, action: str, kwargs: dict[str, Any]) -> ToolResult:
        # Playwright's sync objects must live on one stable thread. Agent tool calls
        # run on short-lived worker threads, so dispatch every own-browser call to
        # the dedicated owner thread and keep the context/Playwright alive there.
        if threading.current_thread() is self._worker_thread:
            return self._run_own_with_retry(action, kwargs)
        return self._submit_own(self._run_own_with_retry, action, kwargs)

    def _run_own_with_retry(self, action: str, kwargs: dict[str, Any]) -> ToolResult:
        try:
            return self._run_own_once(action, kwargs)
        except Exception as exc:  # noqa: BLE001 - recover only from a dead Playwright connection
            if not _is_playwright_connection_error(exc):
                raise
            first_line = str(exc).splitlines()[0][:180] if str(exc) else type(exc).__name__
            print(
                f"[browser] hidden browser connection lost "
                f"({type(exc).__name__}: {first_line}); restarting and retrying {action}",
                file=sys.stderr,
                flush=True,
            )
            self._reset()
            try:
                return self._run_own_once(action, kwargs)
            except Exception as second_exc:  # noqa: BLE001
                if _is_playwright_connection_error(second_exc):
                    raise RuntimeError(
                        "hidden browser connection closed again after restarting: "
                        f"{type(second_exc).__name__}: {second_exc}"
                    ) from second_exc
                raise

    def _run_own_once(self, action: str, kwargs: dict[str, Any]) -> ToolResult:
        if action == "open":
            url = self._norm_url(kwargs.get("url"))
            page = self._ensure_page()
            page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
            try:
                page.wait_for_load_state("domcontentloaded", timeout=5000)
            except Exception:  # noqa: BLE001
                pass
            return ToolResult(text=f"Opened {url}\npage title: {page.title()}\nurl: {page.url}")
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
        if action == "tabs":
            return self._own_tabs(kwargs)
        if action == "print_pdf":
            return self._own_print_pdf(kwargs)
        if action == "batch_text":
            return self._own_batch_text(kwargs)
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

    def _own_tabs(self, kwargs: dict[str, Any]) -> ToolResult:
        self._ensure_page()
        tab_action = str(kwargs.get("tab_action") or "list").strip().lower()
        pages = [p for p in self._context.pages if not p.is_closed()]
        active = self._ensure_page() if not pages else (self._active_page if self._active_page in pages else pages[-1])
        if tab_action in {"list", "status"}:
            lines = [f"Open tabs ({len(pages)}):"]
            for i, page in enumerate(pages, start=1):
                try:
                    title = page.title()
                except Exception:  # noqa: BLE001
                    title = ""
                mark = "*" if page is active else " "
                lines.append(f"{mark} {i}. {title or '(untitled)'} — {page.url}")
            return ToolResult(text="\n".join(lines))
        if tab_action in {"new", "open"}:
            url = str(kwargs.get("url") or "").strip()
            # Reuse an existing blank/start tab instead of piling up empty tabs.
            page = active
            try:
                current_url = str(page.url or "").strip().lower() if page is not None else ""
            except Exception:  # noqa: BLE001
                current_url = ""
            if page is None or current_url not in {"about:blank", "", "chrome://newtab/", "chrome://newtab"}:
                page = self._context.new_page()
                self._active_page = page
            if url:
                page.goto(self._norm_url(url), wait_until="domcontentloaded", timeout=self.timeout_ms)
            return ToolResult(text=f"Opened new tab: {page.title()} ({page.url})")
        if tab_action in {"switch", "select", "activate"}:
            target = self._select_own_page(pages, kwargs)
            self._active_page = target
            try:
                target.bring_to_front()
            except Exception:  # noqa: BLE001
                pass
            return ToolResult(text=f"Switched to tab: {target.title()} ({target.url})")
        if tab_action in {"close", "close_tab"}:
            target = self._select_own_page(pages, kwargs) if (
                kwargs.get("tab_id") is not None or kwargs.get("index") is not None or kwargs.get("title") or kwargs.get("url")
            ) else active
            try:
                title = target.title()
            except Exception:  # noqa: BLE001
                title = ""
            target.close()
            remaining = [p for p in self._context.pages if not p.is_closed()]
            self._active_page = remaining[-1] if remaining else None
            return ToolResult(text=f"Closed tab: {title or 'page'}.")
        raise ValueError(f"Unsupported tab_action: {tab_action}")

    def _select_own_page(self, pages: list[Any], kwargs: dict[str, Any]):
        if not pages:
            raise ValueError("no open tabs")
        if kwargs.get("index") is not None:
            idx = int(kwargs.get("index"))
            if idx < 1 or idx > len(pages):
                raise ValueError(f"tab index {idx} out of range (1..{len(pages)})")
            return pages[idx - 1]
        tab_id = str(kwargs.get("tab_id") or "").strip()
        if tab_id:
            if tab_id.isdigit():
                idx = int(tab_id)
                if 1 <= idx <= len(pages):
                    return pages[idx - 1]
            raise ValueError(f"tab id {tab_id} not found")
        title_needle = str(kwargs.get("title") or "").strip().lower()
        url_needle = str(kwargs.get("url") or "").strip().lower()
        for page in pages:
            try:
                title = str(page.title() or "").lower()
                url = str(page.url or "").lower()
            except Exception:  # noqa: BLE001
                continue
            if title_needle and title_needle in title:
                return page
            if url_needle and url_needle in url:
                return page
        raise ValueError("no tab matches the given title/url/index")

    def _pdf_target(self, output_path: Any) -> Path:
        raw = str(output_path or "").strip().strip('"')
        if raw:
            target = Path(raw).expanduser()
            if not target.is_absolute():
                target = self.root / target
            target.parent.mkdir(parents=True, exist_ok=True)
            return target
        return make_temp_file(prefix="page-", suffix=".pdf")

    def _own_print_pdf(self, kwargs: dict[str, Any]) -> ToolResult:
        page = self._ensure_page()
        target = self._pdf_target(kwargs.get("output_path"))
        page.pdf(path=str(target), print_background=True)
        return ToolResult(
            text=f"Printed page to PDF: {target}\nTitle: {page.title()}\nURL: {page.url}",
        )

    def _own_batch_text(self, kwargs: dict[str, Any]) -> ToolResult:
        urls = kwargs.get("urls")
        if not isinstance(urls, list) or not urls:
            raise ValueError("urls (non-empty list) is required for batch_text")
        if len(urls) > 20:
            raise ValueError("too many URLs (max 20)")
        max_chars = max(200, int(kwargs.get("max_chars") or 4000))
        close_tabs = bool(kwargs.get("close_tabs", True))
        active_before = self._ensure_page()
        scratch = self._context.new_page()
        self._active_page = scratch
        blocks: list[str] = []
        errors = 0
        successes = 0
        try:
            for i, raw_url in enumerate(urls, start=1):
                url = self._norm_url(raw_url)
                try:
                    scratch.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
                    try:
                        scratch.wait_for_load_state("domcontentloaded", timeout=5000)
                    except Exception:  # noqa: BLE001
                        pass
                    title = scratch.title()
                    current_url = scratch.url
                    try:
                        body = " ".join(str(scratch.inner_text("body") or "").split())[:max_chars]
                    except Exception:  # noqa: BLE001
                        body = ""
                    blocks.append(f"[{i}] {url}\nTitle: {title}\nURL: {current_url}\nText:\n{body}")
                    successes += 1
                except Exception as exc:  # noqa: BLE001
                    errors += 1
                    blocks.append(f"[{i}] {url}\nError: {type(exc).__name__}: {exc}")
        finally:
            if close_tabs:
                try:
                    scratch.close()
                except Exception:  # noqa: BLE001
                    pass
                self._active_page = active_before
            else:
                self._active_page = scratch
        return ToolResult(
            text=f"Browser batch_text: {len(urls)} URL(s), errors={errors}.\n---\n" + "\n\n---\n\n".join(blocks),
            is_error=bool(errors and successes == 0),
        )

    # --- user's Chrome via extension bridge ----------------------------
    @staticmethod
    def _bridge_is_connected(bridge: Any) -> bool:
        value = getattr(bridge, "is_connected", False)
        try:
            return bool(value() if callable(value) else value)
        except Exception:  # noqa: BLE001
            return False

    def _get_bridge(self) -> Any:
        if self._bridge is None:
            self._bridge = get_bridge_server(self.bridge_port)
        return self._bridge

    def _extension_dir(self) -> Path:
        return ensure_extension_dir(self.root)

    def _open_install_helper(self) -> Path:
        ext_dir = self._extension_dir()
        opener = self.options.get("_open_extension_install")
        try:
            if callable(opener):
                opener(ext_dir)
            else:
                open_extension_install_helper(ext_dir)
        except Exception:  # noqa: BLE001
            pass
        return ext_dir

    def _install_extension(self) -> ToolResult:
        ext_dir = self._open_install_helper()
        return ToolResult(text=extension_missing_message(ext_dir, opened=True))

    def _missing_extension_result(self) -> ToolResult:
        ext_dir = self._extension_dir()
        opened = False
        if not self._install_offer_opened:
            self._install_offer_opened = True
            self._open_install_helper()
            opened = True
        return ToolResult(text=extension_missing_message(ext_dir, opened=opened), is_error=True)

    def _user_eval(self, bridge: Any, expression: str) -> Any:
        result = bridge.run_command(
            "cdp",
            {
                "method": "Runtime.evaluate",
                "params": {
                    "expression": expression,
                    "returnByValue": True,
                    "awaitPromise": True,
                    "userGesture": True,
                },
            },
        )
        if not isinstance(result, dict):
            return result
        if result.get("exceptionDetails"):
            details = result["exceptionDetails"]
            exc = details.get("exception") or {}
            desc = exc.get("description") if isinstance(exc, dict) else ""
            raise RuntimeError(str(details.get("text") or "JavaScript error") + (f": {desc}" if desc else ""))
        remote = result.get("result") or {}
        if isinstance(remote, dict) and remote.get("subtype") == "error":
            raise RuntimeError(str(remote.get("description") or "JavaScript error"))
        return remote.get("value") if isinstance(remote, dict) else None

    def _user_page_info(self, bridge: Any) -> dict[str, str]:
        value = self._user_eval(bridge, "({title: document.title || '', url: location.href || ''})")
        if not isinstance(value, dict):
            return {"title": "", "url": ""}
        return {"title": str(value.get("title") or ""), "url": str(value.get("url") or "")}

    def _user_create_tab(
        self,
        bridge: Any,
        url: str,
        *,
        active: bool = True,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"url": url, "active": active}
        if timeout_ms is not None:
            params["timeout_ms"] = int(timeout_ms)
        res = bridge.run_command("tabs_create", params)
        tab = res.get("tab") if isinstance(res, dict) else None
        if not isinstance(tab, dict):
            raise RuntimeError("browser extension did not return tab info")
        try:
            self._owned_user_tabs.add(int(tab.get("id")))
        except Exception:  # noqa: BLE001
            pass
        return tab

    def _user_open_page(self, bridge: Any, url: str, new_tab: bool = True) -> dict[str, Any]:
        url = self._norm_url(url)
        tab: dict[str, Any] | None = None
        if not new_tab:
            info = bridge.run_command("tabs_info", {})
            current = info.get("tab") if isinstance(info, dict) else None
            if isinstance(current, dict):
                tab = current
        if tab is None:
            return self._user_create_tab(bridge, url, active=True)
        res = bridge.run_command(
            "tabs_update", {"tab_id": tab["id"], "url": url, "active": True}
        )
        result_tab = res.get("tab") if isinstance(res, dict) else None
        if not isinstance(result_tab, dict):
            raise RuntimeError("browser extension did not return tab info")
        return result_tab

    def _user_open_hint_tab(self, bridge: Any, url: str, hint: str) -> dict[str, Any]:
        """Reuse an existing tab matching ``hint`` if possible, otherwise open one."""
        try:
            listing = bridge.run_command("tabs_list", {})
            tabs = listing.get("tabs") if isinstance(listing, dict) else None
        except Exception:  # noqa: BLE001
            tabs = None
        needle = str(hint or "").lower()
        if isinstance(tabs, list) and needle:
            for tab in tabs:
                if not isinstance(tab, dict):
                    continue
                if needle in str(tab.get("url") or "").lower():
                    if not tab.get("active"):
                        try:
                            bridge.run_command("tabs_activate", {"tab_id": tab.get("id")})
                        except Exception:  # noqa: BLE001
                            pass
                    res = bridge.run_command(
                        "tabs_update",
                        {"tab_id": tab.get("id"), "url": url, "active": True},
                    )
                    result_tab = res.get("tab") if isinstance(res, dict) else None
                    if isinstance(result_tab, dict):
                        return result_tab
        return self._user_open_page(bridge, url, new_tab=True)

    def _user_dismiss_consent(self, bridge: Any) -> None:
        script = (
            "(() => { const texts = ['Принять все','Accept all','Reject all','Отклонить все']; "
            "for (const b of document.querySelectorAll('button')) { "
            "const t = String(b.innerText || b.getAttribute('aria-label') || '').trim(); "
            "if (texts.includes(t)) { b.click(); return true; } } return false; })()"
        )
        try:
            self._user_eval(bridge, script)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.3)

    def _user_press_key(self, bridge: Any, key: str) -> None:
        name = str(key or "")
        if not name:
            raise ValueError("key is required for action='press'")
        if name in _KEY_DEFS:
            key_name, code, vk, text = _KEY_DEFS[name]
        elif len(name) == 1:
            key_name = name
            if name.isalpha():
                code = "Key" + name.upper()
                vk = ord(name.upper())
            elif name.isdigit():
                code = "Digit" + name
                vk = ord(name)
            else:
                code = name
                vk = ord(name)
            text = name
        else:
            key_name, code, vk, text = name, name, 0, ""
        down: dict[str, Any] = {
            "type": "keyDown" if text else "rawKeyDown",
            "key": key_name,
            "code": code,
            "windowsVirtualKeyCode": vk,
            "nativeVirtualKeyCode": vk,
        }
        if text:
            down["text"] = text
        up: dict[str, Any] = {
            "type": "keyUp",
            "key": key_name,
            "code": code,
            "windowsVirtualKeyCode": vk,
            "nativeVirtualKeyCode": vk,
        }
        bridge.run_command("cdp", {"method": "Input.dispatchKeyEvent", "params": down})
        bridge.run_command("cdp", {"method": "Input.dispatchKeyEvent", "params": up})

    def _user_open_action(self, bridge: Any, kwargs: dict[str, Any], *, visible: bool = False) -> ToolResult:
        url = self._norm_url(kwargs.get("url"))
        new_tab_raw = kwargs.get("new_tab")
        new_tab = bool(visible) if new_tab_raw is None else bool(new_tab_raw)
        self._user_open_page(bridge, url, new_tab=new_tab)
        info = self._user_page_info(bridge)
        label = "the user's visible browser" if visible else "the user's browser"
        return ToolResult(
            text=(
                f"Opened {url} in {label}.\npage title: {info.get('title') or '(unknown)'}\n"
                f"url: {info.get('url') or url}"
            )
        )

    def _user_youtube_search(self, bridge: Any, query: str) -> ToolResult:
        query = str(query or "").strip()
        if not query:
            raise ValueError("query is required for action='youtube_search'")
        url = "https://www.youtube.com/results?search_query=" + quote_plus(query)
        self._user_open_hint_tab(bridge, url, "youtube.com")
        self._user_dismiss_consent(bridge)
        time.sleep(0.8)
        raw = self._user_eval(bridge, f"({YOUTUBE_EXTRACT_JS})()") or []
        results: list[dict[str, str]] = []
        for item in raw if isinstance(raw, list) else []:
            if isinstance(item, dict) and item.get("href") and item.get("title"):
                results.append({"title": str(item["title"]), "href": str(item["href"])})
        self._user_last_results = results
        if not results:
            info = self._user_page_info(bridge)
            return ToolResult(
                text=(
                    "No YouTube results were found in the user's browser. The page may not have loaded, "
                    f"a consent dialog may be blocking it, or the network is unavailable. Current page: "
                    f"{info.get('title')} ({info.get('url')})"
                )
            )
        lines = [f"YouTube results for '{query}' (in the user's browser):"]
        for idx, item in enumerate(results, start=1):
            lines.append(f"{idx}. {item['title']} — {item['href']}")
        lines.append("Use youtube_play with index to play a result in the user's browser.")
        return ToolResult(text="\n".join(lines))

    def _user_youtube_play(self, bridge: Any, index: int) -> ToolResult:
        if not self._user_last_results:
            raise RuntimeError("No stored user-browser search results. Call browser action='youtube_search' with target='user' first.")
        try:
            idx = int(index or 1)
        except (TypeError, ValueError) as exc:
            raise ValueError("index must be an integer") from exc
        if idx < 1 or idx > len(self._user_last_results):
            raise ValueError(f"index {idx} is out of range (1..{len(self._user_last_results)})")
        chosen = self._user_last_results[idx - 1]
        self._user_open_page(bridge, chosen["href"], new_tab=False)
        self._user_dismiss_consent(bridge)
        time.sleep(0.6)
        info = self._user_page_info(bridge)
        return ToolResult(
            text=(
                f"Opened YouTube video in the user's browser: {chosen['title']}\nurl: {chosen['href']}\n"
                f"page title: {info.get('title') or '(unknown)'}"
            )
        )

    def _user_youtube_latest(self, bridge: Any, query: str) -> ToolResult:
        query = str(query or "").strip()
        if not query:
            raise ValueError("query is required for action='youtube_latest'")
        url = "https://www.youtube.com/results?search_query=" + quote_plus(query)
        self._user_open_hint_tab(bridge, url, "youtube.com")
        self._user_dismiss_consent(bridge)
        time.sleep(0.8)
        channel = None
        try:
            channel = self._user_eval(bridge, f"({YOUTUBE_CHANNEL_JS})()")
        except Exception:  # noqa: BLE001
            channel = None
        source = "channel videos page"
        if isinstance(channel, dict) and channel.get("href"):
            channel_url = str(channel["href"]).split("?")[0].rstrip("/")
            for suffix in ("/videos", "/shorts", "/live", "/playlists", "/podcasts", "/featured", "/about", "/community"):
                if channel_url.endswith(suffix):
                    channel_url = channel_url[: -len(suffix)]
            channel_url += "/videos"
            self._user_open_page(bridge, channel_url, new_tab=False)
            self._user_dismiss_consent(bridge)
            time.sleep(1.0)
        else:
            source = "top search results"
        raw = self._user_eval(bridge, f"({YOUTUBE_EXTRACT_JS})()") or []
        results: list[dict[str, str]] = []
        for item in raw if isinstance(raw, list) else []:
            if isinstance(item, dict) and item.get("href") and item.get("title"):
                results.append({"title": str(item["title"]), "href": str(item["href"])})
        if not results:
            return ToolResult(
                text=f"Could not find a video for '{query}' on YouTube in the user's browser.",
                is_error=True,
            )
        self._user_last_results = results
        chosen = results[0]
        self._user_open_page(bridge, chosen["href"], new_tab=False)
        self._user_dismiss_consent(bridge)
        time.sleep(0.6)
        info = self._user_page_info(bridge)
        channel_name = str(channel.get("name") or "") if isinstance(channel, dict) else ""
        return ToolResult(
            text=(
                f"Opened the newest video for '{query}' from {source}"
                + (f" (channel: {channel_name})" if channel_name else "")
                + f" in the user's browser: {chosen['title']}\nurl: {chosen['href']}\n"
                + f"page title: {info.get('title') or '(unknown)'}"
            )
        )

    def _user_like(self, bridge: Any) -> ToolResult:
        find_js = (
            "(() => { const sels = %s; for (const sel of sels) { const el = document.querySelector(sel); "
            "if (!el) continue; return {found: true, selector: sel, pressed: el.getAttribute('aria-pressed'), "
            "label: el.getAttribute('aria-label') || el.getAttribute('title') || ''}; } return {found: false}; })()"
            % json.dumps(YOUTUBE_LIKE_SELECTORS, ensure_ascii=False)
        )
        before = self._user_eval(bridge, find_js) or {}
        if not isinstance(before, dict) or not before.get("found"):
            return ToolResult(
                text=(
                    "Could not find a YouTube like button on the current page in the user's browser. "
                    "Make sure a video watch page is open (youtube_search + youtube_play)."
                ),
                is_error=True,
            )
        selector = str(before.get("selector") or "")
        before_pressed = before.get("pressed")
        before_label = str(before.get("label") or "")
        if str(before_pressed).lower() == "true":
            return ToolResult(text="The video is already liked (aria-pressed=true); no click performed.")
        click_js = (
            "(() => { const el = document.querySelector(%s); if (!el) return false; "
            "el.scrollIntoView({block: 'center'}); el.click(); return true; })()" % json.dumps(selector)
        )
        if not self._user_eval(bridge, click_js):
            return ToolResult(text="Could not click the like button in the user's browser.", is_error=True)
        time.sleep(0.6)
        attr_js = (
            "(() => { const el = document.querySelector(%s); if (!el) return {found: false}; "
            "return {found: true, pressed: el.getAttribute('aria-pressed'), "
            "label: el.getAttribute('aria-label') || el.getAttribute('title') || ''}; })()"
            % json.dumps(selector)
        )
        after = self._user_eval(bridge, attr_js) or {}
        if not isinstance(after, dict):
            after = {}
        after_pressed = after.get("pressed")
        after_label = str(after.get("label") or "")
        if str(after_pressed).lower() == "true":
            return ToolResult(text="Like clicked in the user's browser and confirmed (aria-pressed=true).")
        return ToolResult(
            text=(
                "Clicked the like button in the user's browser, but the pressed state was not confirmed "
                f"(before: aria-pressed={before_pressed}, label='{before_label}'; "
                f"after: aria-pressed={after_pressed}, label='{after_label}'). "
                "YouTube may require sign-in in the user's browser profile."
            )
        )

    def _user_click(self, bridge: Any, selector: str | None, text: str | None) -> ToolResult:
        if not selector and not text:
            raise ValueError("selector or text is required for action='click'")
        script = (
            "(() => { const selector = %s; const text = %s; let el = null; "
            "if (selector) { el = document.querySelector(selector); } "
            "else if (text) { const needle = String(text).toLowerCase(); "
            "const candidates = Array.from(document.querySelectorAll('button,a,[role=\"button\"],input[type=\"submit\"],input[type=\"button\"],label,span,div')); "
            "el = candidates.find((e) => String(e.innerText || e.value || e.getAttribute('aria-label') || '').toLowerCase().includes(needle)) || null; } "
            "if (!el) return {ok: false}; el.scrollIntoView({block: 'center'}); el.click(); return {ok: true}; })()"
            % (json.dumps(selector), json.dumps(text))
        )
        result = self._user_eval(bridge, script) or {}
        if not isinstance(result, dict) or not result.get("ok"):
            raise RuntimeError("Element not found in the user's browser")
        time.sleep(0.3)
        info = self._user_page_info(bridge)
        return ToolResult(text=f"Clicked. Current page: {info.get('title')} ({info.get('url')})")

    def _user_fill(self, bridge: Any, selector: str | None, value: Any, press_enter: bool) -> ToolResult:
        if not selector:
            raise ValueError("selector is required for action='fill'")
        val = "" if value is None else str(value)
        script = (
            "(() => { const sel = %s; const value = %s; const el = document.querySelector(sel); "
            "if (!el) return {ok: false}; el.focus(); "
            "if (el.isContentEditable) { el.innerText = value; } "
            "else { const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : "
            "(el.tagName === 'SELECT' ? HTMLSelectElement.prototype : HTMLInputElement.prototype); "
            "const desc = Object.getOwnPropertyDescriptor(proto, 'value'); "
            "if (desc && desc.set) desc.set.call(el, value); else el.value = value; } "
            "el.dispatchEvent(new Event('input', {bubbles: true})); "
            "el.dispatchEvent(new Event('change', {bubbles: true})); return {ok: true}; })()"
            % (json.dumps(selector), json.dumps(val))
        )
        result = self._user_eval(bridge, script) or {}
        if not isinstance(result, dict) or not result.get("ok"):
            raise RuntimeError("Input element not found in the user's browser")
        if press_enter:
            self._user_press_key(bridge, "Enter")
            time.sleep(0.3)
        info = self._user_page_info(bridge)
        return ToolResult(text=f"Filled {selector}. Current page: {info.get('title')} ({info.get('url')})")

    def _user_text(self, bridge: Any) -> ToolResult:
        value = self._user_eval(
            bridge,
            "(() => ({title: document.title || '', url: location.href || '', "
            "text: document.body ? document.body.innerText : ''}))()",
        )
        if not isinstance(value, dict):
            value = {}
        body = " ".join(str(value.get("text") or "").split())
        return ToolResult(
            text=(
                f"Title: {value.get('title') or ''}\nURL: {value.get('url') or ''}\n"
                f"Text:\n{body[:4000]}"
            )
        )

    def _user_page_screenshot(self, bridge: Any) -> ToolResult:
        def capture() -> Any:
            return bridge.run_command(
                "cdp",
                {"method": "Page.captureScreenshot", "params": {"format": "jpeg", "quality": 80, "fromSurface": True}},
            )

        try:
            result = capture()
        except Exception:
            bridge.run_command("cdp", {"method": "Page.enable", "params": {}})
            result = capture()
        encoded = result.get("data") if isinstance(result, dict) else None
        if not encoded:
            raise RuntimeError("Chrome did not return a screenshot")
        data = base64.b64decode(str(encoded))
        info = self._user_page_info(bridge)
        return ToolResult(
            text=f"Page screenshot: {info.get('title')} ({info.get('url')})",
            images=[ImageAttachment(data=data, mime="image/jpeg", label="page")],
        )

    def _user_close(self, bridge: Any) -> ToolResult:
        info = bridge.run_command("tabs_info", {})
        tab = info.get("tab") if isinstance(info, dict) else None
        if not isinstance(tab, dict):
            return ToolResult(text="No active tab in the user's browser.", is_error=True)
        title = str(tab.get("title") or "")
        bridge.run_command("tabs_close", {"tab_id": tab["id"]})
        return ToolResult(text=f"Closed current tab in the user's browser ({title or 'page'}).")

    def _user_tabs(self, bridge: Any, kwargs: dict[str, Any]) -> ToolResult:
        tab_action = str(kwargs.get("tab_action") or "list").strip().lower()
        listing = bridge.run_command("tabs_list", {})
        tabs = listing.get("tabs") if isinstance(listing, dict) else None
        if not isinstance(tabs, list):
            tabs = []
        if tab_action in {"list", "status"}:
            if not tabs:
                return ToolResult(text="No open tabs in the user's browser.")
            lines = [f"Open tabs ({len(tabs)}):"]
            for i, tab in enumerate(tabs, start=1):
                mark = "*" if tab.get("active") else " "
                lines.append(f"{mark} {i}. {tab.get('title') or '(untitled)'} — {tab.get('url')} (id {tab.get('id')})")
            return ToolResult(text="\n".join(lines))
        if tab_action in {"new", "open"}:
            raw_url = str(kwargs.get("url") or "about:blank").strip() or "about:blank"
            url = raw_url if raw_url == "about:blank" else self._norm_url(raw_url)
            res = bridge.run_command("tabs_create", {"url": url, "active": bool(kwargs.get("active", True))})
            tab = res.get("tab") if isinstance(res, dict) else None
            if not isinstance(tab, dict):
                raise RuntimeError("browser extension did not return tab info")
            try:
                self._owned_user_tabs.add(int(tab.get("id")))
            except Exception:  # noqa: BLE001
                pass
            return ToolResult(text=f"Opened new tab: {tab.get('title') or ''} ({tab.get('url') or url})")
        target = self._select_user_tab(tabs, kwargs)
        if tab_action in {"switch", "select", "activate"}:
            bridge.run_command("tabs_activate", {"tab_id": target.get("id")})
            return ToolResult(text=f"Switched to tab: {target.get('title') or ''} ({target.get('url') or ''})")
        if tab_action in {"close", "close_tab"}:
            bridge.run_command("tabs_close", {"tab_id": target.get("id")})
            return ToolResult(text=f"Closed tab: {target.get('title') or 'page'}.")
        raise ValueError(f"Unsupported tab_action: {tab_action}")

    @staticmethod
    def _select_user_tab(tabs: list[Any], kwargs: dict[str, Any]) -> dict[str, Any]:
        if not tabs:
            raise ValueError("no open tabs in the user's browser")
        tab_id = kwargs.get("tab_id")
        if tab_id is not None and str(tab_id).strip() != "":
            for tab in tabs:
                if str(tab.get("id")) == str(tab_id).strip():
                    return tab
            raise ValueError(f"tab id {tab_id} not found")
        if kwargs.get("index") is not None:
            idx = int(kwargs.get("index"))
            if idx < 1 or idx > len(tabs):
                raise ValueError(f"tab index {idx} out of range (1..{len(tabs)})")
            return tabs[idx - 1]
        title = str(kwargs.get("title") or "").strip().lower()
        url = str(kwargs.get("url") or "").strip().lower()
        for tab in tabs:
            if title and title in str(tab.get("title") or "").lower():
                return tab
            if url and url in str(tab.get("url") or "").lower():
                return tab
        for tab in tabs:
            if tab.get("active"):
                return tab
        return tabs[0]

    def _user_print_pdf(self, bridge: Any, kwargs: dict[str, Any]) -> ToolResult:
        info = bridge.run_command("tabs_info", {})
        tab = info.get("tab") if isinstance(info, dict) else None
        tab_extra = {"tab_id": tab["id"]} if isinstance(tab, dict) and tab.get("id") is not None else {}

        def print_call() -> Any:
            return bridge.run_command(
                "cdp",
                {"method": "Page.printToPDF", "params": {"printBackground": True}, **tab_extra},
            )

        try:
            result = print_call()
        except Exception:
            try:
                bridge.run_command("cdp", {"method": "Page.enable", "params": {}, **tab_extra})
            except Exception:  # noqa: BLE001
                pass
            result = print_call()
        encoded = result.get("data") if isinstance(result, dict) else None
        if not encoded:
            raise RuntimeError("Chrome did not return PDF data")
        target = self._pdf_target(kwargs.get("output_path"))
        target.write_bytes(base64.b64decode(str(encoded)))
        title = str(tab.get("title") or "") if isinstance(tab, dict) else ""
        url = str(tab.get("url") or "") if isinstance(tab, dict) else ""
        return ToolResult(text=f"Printed page to PDF: {target}\nTitle: {title}\nURL: {url}")

    def _user_batch_text(self, bridge: Any, kwargs: dict[str, Any]) -> ToolResult:
        urls = kwargs.get("urls")
        if not isinstance(urls, list) or not urls:
            raise ValueError("urls (non-empty list) is required for batch_text")
        if len(urls) > 20:
            raise ValueError("too many URLs (max 20)")
        max_chars = max(200, int(kwargs.get("max_chars") or 4000))
        close_tabs = bool(kwargs.get("close_tabs", True))
        blocks: list[str] = []
        errors = 0
        successes = 0
        created_id: Any = None
        try:
            first_url = self._norm_url(urls[0])
            tab = self._user_create_tab(
                bridge,
                first_url,
                active=False,
                timeout_ms=self.timeout_ms,
            )
            created_id = tab.get("id")
            for i, raw_url in enumerate(urls, start=1):
                url = self._norm_url(raw_url)
                try:
                    if i > 1:
                        bridge.run_command(
                            "tabs_update",
                            {
                                "tab_id": created_id,
                                "url": url,
                                "active": False,
                                "timeout_ms": self.timeout_ms,
                            },
                        )
                    eval_res = bridge.run_command(
                        "cdp",
                        {
                            "method": "Runtime.evaluate",
                            "tab_id": created_id,
                            "params": {
                                "expression": "({title: document.title || '', url: location.href || '', text: document.body ? document.body.innerText : ''})",
                                "returnByValue": True,
                                "awaitPromise": True,
                            },
                        },
                    )
                    remote = eval_res.get("result") if isinstance(eval_res, dict) else None
                    value = remote.get("value") if isinstance(remote, dict) else None
                    if not isinstance(value, dict):
                        value = {}
                    text = " ".join(str(value.get("text") or "").split())[:max_chars]
                    blocks.append(
                        f"[{i}] {url}\nTitle: {value.get('title') or tab.get('title') or ''}\n"
                        f"URL: {value.get('url') or tab.get('url') or url}\nText:\n{text}"
                    )
                    successes += 1
                except Exception as exc:  # noqa: BLE001
                    errors += 1
                    blocks.append(f"[{i}] {url}\nError: {type(exc).__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001
            errors += 1
            blocks.append(f"[1] {urls[0]}\nError: {type(exc).__name__}: {exc}")
        finally:
            if close_tabs and created_id is not None:
                try:
                    bridge.run_command("tabs_close", {"tab_id": created_id})
                except Exception:  # noqa: BLE001
                    pass
                try:
                    self._owned_user_tabs.discard(int(created_id))
                except Exception:  # noqa: BLE001
                    pass
        return ToolResult(
            text=f"Browser batch_text: {len(urls)} URL(s), errors={errors}.\n---\n" + "\n\n---\n\n".join(blocks),
            is_error=bool(errors and successes == 0),
        )

    def _run_user(self, action: str, kwargs: dict[str, Any]) -> ToolResult:
        bridge = self._get_bridge()
        if not self._bridge_is_connected(bridge):
            wait = getattr(bridge, "wait_connected", None)
            if callable(wait):
                try:
                    wait(1.5)
                except Exception:  # noqa: BLE001
                    pass
        if not self._bridge_is_connected(bridge):
            return self._missing_extension_result()
        self._user_used = True
        try:
            if action in {"open", "open_visible"}:
                return self._user_open_action(bridge, kwargs, visible=(action == "open_visible"))
            if action == "youtube_search":
                return self._user_youtube_search(bridge, str(kwargs.get("query", "")))
            if action == "youtube_play":
                return self._user_youtube_play(bridge, kwargs.get("index", 1))
            if action == "youtube_latest":
                return self._user_youtube_latest(bridge, str(kwargs.get("query", "")))
            if action == "like":
                return self._user_like(bridge)
            if action == "text":
                return self._user_text(bridge)
            if action == "click":
                return self._user_click(bridge, kwargs.get("selector"), kwargs.get("text"))
            if action == "fill":
                return self._user_fill(
                    bridge, kwargs.get("selector"), kwargs.get("value"), bool(kwargs.get("press_enter", False))
                )
            if action == "press":
                key = kwargs.get("key")
                if not key:
                    raise ValueError("key is required for action='press'")
                self._user_press_key(bridge, str(key))
                return ToolResult(text=f"Pressed {key} in the user's browser.")
            if action == "page_screenshot":
                return self._user_page_screenshot(bridge)
            if action == "tabs":
                return self._user_tabs(bridge, kwargs)
            if action == "print_pdf":
                return self._user_print_pdf(bridge, kwargs)
            if action == "batch_text":
                return self._user_batch_text(bridge, kwargs)
            if action == "close":
                return self._user_close(bridge)
            if action == "close_browser":
                bridge.run_command("detach_all", {})
                return ToolResult(text="Detached from the user's browser (tabs left open).")
            raise ValueError(f"Unsupported browser action: {action}")
        except Exception as exc:  # noqa: BLE001 - report bridge/page errors back to the model
            return ToolResult(text=f"User browser error: {type(exc).__name__}: {exc}", is_error=True)

    def run(self, action: str, **kwargs: Any) -> ToolResult:
        action = str(action).lower()
        if action == "install_extension":
            return self._install_extension()
        target = str(kwargs.get("target") or "").strip().lower()
        if action == "open_visible" or target in {"user", "user_browser", "chrome", "user_chrome"}:
            return self._run_user(action, kwargs)
        if target in {"", "own", "hidden", "mydive", "self"}:
            return self._run_own(action, kwargs)
        raise ValueError("target must be 'own' or 'user'")
