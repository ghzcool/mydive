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
Delegate a software task to an OpenCode session through the `opencode` CLI.

- Args: `action` (`run`, `start`, `status`, `result`), `prompt`, `project_dir`, `session_id`, `continue_last`, `timeout_s`, `model`, `auto_approve`.
- `run`: runs `opencode run --format json` synchronously in `project_dir`, parses the JSON event stream for the session id and final text, and returns both.
- `start`: launches the same command in a background job and returns a job id immediately.
- `status` / `result`: inspect or retrieve background job output.
- Completed background jobs are reported through the runtime notification callback (spoken/written) when configured.

## Adding a tool

Subclass `Tool` in `src/mydive/tools/`, implement `name`, `description`, `parameters` (JSON Schema) and `run(**kwargs) -> ToolResult`, then register it in `build_default_registry()`. Update this file in the same change.
