# MyDive — Agent Tools

Tools are registered in a `ToolRegistry` and exposed to the LLM as OpenAI function-calling schemas. Each tool returns a `ToolResult(text, images=[])`; images (screenshots) are attached to the conversation as data URLs.

## Tool list

### `screenshot`
Capture the screen on demand (not continuous).

- Args: `monitor` (1-based monitor index, default 1 = primary), `region` (`[x, y, width, height]` in screen pixels, optional), `max_width` (default 1600).
- Returns: a text description with original and returned image dimensions and scale factor, plus a JPEG image.
- Mouse/keyboard tools use original screen pixel coordinates. If the returned image is scaled, the model must multiply image coordinates by the reported scale factor.

### `mouse`
Control the cursor with pyautogui.

- Args: `action` (`move`, `click`, `double_click`, `right_click`, `drag`, `scroll`), `x`, `y`, `to_x`, `to_y`, `button` (`left`/`right`/`middle`), `clicks`, `duration`.
- `drag` moves to `(x, y)`, holds the button, moves to `(to_x, to_y)`, releases.
- `scroll` uses `clicks` (positive = up) at optional `(x, y)`.

### `keyboard`
Type text and press keys.

- Args: `action` (`type`, `press`, `hotkey`), `text`, `key`, `keys` (list for `hotkey`, e.g. `["ctrl", "shift", "t"]`).
- `type` uses clipboard paste for reliable Unicode (including Cyrillic) and restores the previous text clipboard content afterwards.
- `hotkey` supports names such as `ctrl`, `alt`, `shift`, `win`, `enter`, `esc`, `tab`, `f1`–`f12`, letters and digits.

### `windows`
Inspect and manage top-level windows and apps.

- Args: `action` (`list`, `focus`, `minimize`, `maximize`, `restore`, `close`, `open`), `title` (substring for window actions), `target` (URL or app/path for `open`).
- `open` uses the default browser for URLs and `os.startfile` for applications/paths.
- `close` closes the matching window (or the active window if `title` is omitted).

### `system`
Direct OS actions that do not depend on mouse/keyboard.

- Args: `action` (`volume`, `media`, `clipboard_get`, `clipboard_set`, `lock`), `volume_action` (`up`, `down`, `set`, `mute`, `unmute`, `toggle`, `status`), `value` (0–100 for `set`), `media_action` (`play_pause`, `next`, `previous`, `stop`), `text` (clipboard set).
- Volume uses `pycaw` (Windows Core Audio); media keys use `keybd_event`.

### `shell`
Run a terminal command with a timeout and return exit code, stdout and stderr.

- Args: `command` (string), `timeout_s` (default 60), `cwd` (optional directory).
- Output is truncated to a safe size. Long-running commands should use a timeout.
- Dangerous patterns (e.g. recursive deletes, disk formatting, force-push, registry deletion, piping downloads into a shell) require confirmation via the agent's confirmation callback. In voice mode without a confirmation flow they are refused with an explanatory error.

### `opencode`
Delegate a software/coding task to the OpenCode CLI (`opencode run --format json`) in a project directory.

- Args:
  - `action`: `run` (blocking, returns session id, tools used and final text), `start` (background job, returns `job_id` immediately), `status` / `result` (inspect a background job by `job_id`), `sessions` (list remembered project sessions).
  - `prompt`: task description (required for `run`/`start`).
  - `project_dir`: absolute path, or a name/path relative to `tools.opencode.projects_root`; missing directories are created automatically. Defaults to `default_project_dir`, then `projects_root`.
  - `session_id`: explicit OpenCode session to continue.
  - `new_session`: start a fresh session instead of the stored one for the project.
  - `continue_last`: pass OpenCode's `-c` flag when no stored session exists for the project.
  - `timeout_s`: per-call timeout (default `tools.opencode.timeout_s`, 600 s).
- Session behavior: the first run in a project stores the returned `sessionID` in `.mydive/opencode_sessions.json` (untracked); later runs with the same `project_dir` automatically pass `-s <session_id>`, so follow-up requests continue the conversation.
- Completion notifications: `start` jobs run in a daemon thread; when finished, the configured `notify` callback prints `[notification] ...` and, in voice mode, speaks the result. In voice mode the notification is played without closing the microphone stream.
- Config (`[tools.opencode]`): `opencode_bin` (default `opencode`), `model` (empty = OpenCode default; can be e.g. `opencode-go/deepseek-v4.1-flash`), `timeout_s`, `default_project_dir`, `projects_root` (this repo's default: `C:/fun`), `auto_approve` (passes `--auto`; off by default). The `OPENCODE_API_KEY` from `.env` is inherited by the subprocess environment.

## Adding a tool

Subclass `Tool` in `src/mydive/tools/`, implement `name`, `description`, `parameters` (JSON Schema) and `run(**kwargs) -> ToolResult`, then register it in `build_default_registry()`. Update this file in the same change.
