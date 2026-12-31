# 21 Python API, MCP and AI assistance

[Return to the main contents](00_Annotation_Reviewer_User_Manual.md)

Open **AI** on the bottom toolbar and select a provider in **Settings**. For an external Python or MCP client, connect through **Display → Others → MCP**. Exporting and replaying an operation package requires no model connection. See [Chapter 19](19_Reproducible_Analysis_and_Replay.md).

## 21.1 Interfaces and use cases

| Task | Entry point |
| --- | --- |
| Inspect a live project, navigate frames or assist with editing | Connect a separate Python process or a stdio MCP client through **Display → Others → MCP** |
| Ask questions or request an operation inside Reviewer | **AI** beside **Open Boutlist** in the bottom toolbar. No MCP session is required. |
| Develop a tool or test state directly inside the application | Use `window.reviewer_api` without starting MCP |
| Share reviewed results and independent analysis code | Use [**File** → **Script**](22_Output_Data_Analysis_Guide.md#227-run-and-verify-a-script) |
| Analyse saved annotations without a window | Use the Reader and offline examples in [Chapter 22](22_Output_Data_Analysis_Guide.md) |

External clients connect to this window through a local socket. The assistant sends requests to a provider you select. They share operations and have independent permissions. Start with a project copy.

## 21.2 MCP connections and permissions

1. Open **Display → Others → MCP → Details**. Select **Disabled**, **Read only** or **Read and write** for this run. A fresh installation starts read only. Explicit off preferences are respected. Use the outer **Enable** checkbox and save Others or All to set startup access. Write permission always requires a new grant after restart. See [Video Ch. 8, Lesson 07 · 10:02](https://www.youtube.com/watch?v=PBQZhfKY66g&t=602s).
2. **Read only** permits 12 queries including frames, annotations, paths and unsaved changes. **Read and write** permits another 25 actions including edits, undo and file writes. A permission change immediately affects all external clients of this window. **Disabled** closes the listener and invalidates the session key. Closing the built-in assistant leaves MCP available.
3. **Copy configuration** provides single-session JSON. Reviewer uses a local socket and a stdio adapter. The default command uses `uv` to run `scripts/reviewer_mcp.py` and may download dependencies on first use. Alternatively, specify a Python 3.11+ executable with `mcp>=1.20,<2` and `PySide6-Essentials>=6.7,<7`, pass only the absolute script path and retain the `AR_REVIEWER_SESSION` environment variable. Keep this configuration out of repositories, shared files and chat messages.
4. Open a project copy. In the external client ask “Use reviewer state and scene to report the current frame, selected IDs and unsaved state without making changes.” To test writes, enable read and write, read the latest revision, change one box, check annotations and history, then undo. Wait for the overlay frame to match the target frame before interpreting images. Handle native pickers, permissions and unlisted confirmations locally. After a pending response or timeout check state before retrying. The first operation may still finish.

### 21.2.1 External client configuration

| Client | Steps |
| --- | --- |
| Codex desktop or CLI | Click **Copy Codex TOML** once. **Add** or replace only the `[mcp_servers.reviewer]` and matching `.env` sections in `~/.codex/config.toml`. On Windows the default directory is `%USERPROFILE%\.codex`. Use `CODEX_HOME` if customised. Reconnect MCP or restart Codex after initial setup, then call `state`. |
| Claude Desktop, Claude Code or Cursor | Merge the copied `reviewer` entry under `mcpServers` in private client settings or copy its three fields to a STDIO setup form. Restart the service and check its tools. |
| VS Code | **Add** the `reviewer` entry under `servers` in the user's MCP configuration. **Set** `"type":"stdio"`, keep `command`, `args` and `env`, then start the service. |
| Other MCP clients and custom applications | Use the same stdio fields or call Python directly as shown in 16.3. HTTP-only clients require an adapter. |

**Automatic reconnection.** The TOML entry `AR_REVIEWER_DISCOVERY` points to a local file for the current user. Reviewer refreshes the session key on each enabled startup. Codex can start first. Its next call connects once Reviewer is available. After a restart or re-enabling access, read `state.mcp_access` and pass the complete new `revision` for edits. Codex may list all 38 tools even while offline. Reviewer checks each call against the current permission. If windows share settings, only the window holding the file lock provides automatic access. Copy TOML again if you move the script or change settings paths. See [Video Ch. 8, Lesson 08 · 10:56](https://www.youtube.com/watch?v=PBQZhfKY66g&t=656s).

**Temporary access.** Replace the JSON value of `AR_REVIEWER_SESSION` after a restart or disabling access. Both connection methods are local. Keep the discovery file and session key private. Cloud clients may send content to their service. External chats work independently of the built-in assistant.

## 21.3 Access from an external Python process

Open a project and start a session. For automatic reconnection use the TOML value of `AR_REVIEWER_DISCOVERY`. For temporary access set `AR_REVIEWER_SESSION` to the value in the configuration's `env` section. Keep the actual value out of scripts, logs and shared files. **Run** the following from the source root with PySide6 or PySide6 Essentials. Do not call this synchronous client from the Reviewer GUI thread.

```python
from scripts.reviewer_mcp import request

tools = request("tools")
state = request("state")
rows = request("annotations", start=state["frame"])
tabs = request("controls", query="command_mode_tabs")
print(state["frame"], rows["total"])
print(tabs["command_mode_tabs"]["choices"])
print([tool["name"] for tool in tools])
```

## 21.4 State queries and available actions

`request("tools")` returns the current tools and schemas. Read-only access includes `state`, `annotations`, `scene`, `image`, `window_info`, `project`, `controls`, `table`, `items`, `history`, `trajectory_state` and `jobs`. Enabling 26 actions gives 38 tools in total. Request one `project` section at a time using `section` with `points`, `events`, `event_types`, `scale`, `scale_draft`, `camera`, `roi` or `timeline`. Inspect scale drafts separately from committed calibration. See [Video Ch. 8, Lesson 10 · 15:28](https://www.youtube.com/watch?v=PBQZhfKY66g&t=928s).

Open **Display → Others → MCP → Details → Tools** for all signatures, permissions and descriptions. A trailing question mark marks an optional parameter. The current MCP session executes only authorised calls. The extra in-process Python operation `snapshot` brings that total to 36.

| Purpose | Tools |
| --- | --- |
| Window, annotations and project | `window_info`, `state`, `scene`, `image`, `annotations`, `project` |
| Controls and history | `controls`, `items`, `table`, `history`, `trajectory_state` |
| Files, navigation and selection | `open_file`, `save_as`, `playback`, `seek`, `select` |
| Edits and history navigation | `edit`, `edit_range`, `update_box`, `undo`, `redo` |
| Interaction and tracking | `dialog_choice`, `control`, `shortcut`, `canvas`, `tracking`, `trajectory` |
| Ranges and project edits | `batch`, `events`, `camera`, `scale` |
| Tasks and output | `jobs` (read only), `cancel_job`, `export_video`, `inference`, `source_edit`, `build_indexes` |

- `state` reports selection, revision, unsaved status, any staged box and Script status. `annotations` reads up to 5,000 working rows per page. Uncommitted drawings are separate. `image` returns PNG or JPEG bytes in process, base64 in the external helper and image content over MCP.
- `controls` accepts `query`, `visible_only`, `offset` and `limit`. Prefer stable attribute names. Rediscover names starting with `@` after rebuilding a dialog. `table` returns up to 200 rows per page. Source frames start at 1. Control and table indices start at 0.
- `window_info()` reads the main title, logical size and visible labels. Use `image(layer="window")` for the main window, `layer="dialog"` for a dialog or `image(layer="control", name=...)` for a visible control. Identify a modeless dialog by naming one of its controls. The `rect` in `controls` uses logical pixels relative to the owning window. Cropping precedes resizing with `max_side`. Screenshots and tutorial recordings share the same mask for populated secret fields. Check visible settings, assistant conversations, paths and annotations before sharing.
- For supported workflow prompts, read `window_info(layer="dialog")`, check `message` and choose the exact label from `choices`. Send that `choice` to `dialog_choice` with the same response’s `prompt` and `revision`. Read again if the prompt changes. Use `control` for regular buttons. Send a key to a visible input with `shortcut(key="Return", target=name)` or omit `target` for the main window.
- `control` takes `name`, `verb` and optional `value`. Use `click` for buttons, `trigger` for actions, `check` for checkboxes, `index` for tabs and choices, `value` for numbers, `text` for input and `submit` for a line edit. Table `select` and `activate` take `[row, column]`. Only visible, enabled controls offer verbs. Session settings, password fields, standard confirmations and file pickers are excluded.

- Read templates and filter trees with `items`. The path `[0,1]` denotes the second child of the first group. Pass a path to `control` with `choose` or `activate_item`. Use `[path,true]` or `[path,false]` for `expand` and `check_item`. In the batch table, `drop_videos` takes a list of absolute local paths. Discover available choices in tracking setup, overlap resolution and settings dialogs with `controls`.
- `history` pages through the newest document commands first. Use `redo=true` for the redo stack. For local curve undo, check `trajectory_state`. Filter `annotations` with `track_id`, `start` and `end` to inspect a track.
- `seek`, `playback`, `select`, `undo` and `redo` use the active editor. `edit` supports `add`, `class`, `delete`, `set_id` and `update_box` on one row. Address existing rows by `_review_uid`. Boxes use centre `x, y` and size `w, h` in source pixels. Choose a class from `state.classes`.
- `canvas` takes a paused `frame` and `points` such as `[[120,80]]` for a click or a path for dragging. Use `space="source"` for image pixels or `space="widget"` for logical canvas pixels. For cropped or resized images use the mapping in section 21.9. Optional arguments include `button`, `modifiers` and `double`. Qt delivers events directly to the active canvas tool without moving the desktop pointer. Check the result in the affected rows.

All external actions require local permission and a fresh `revision` from `state`. In process, pass `allow_actions=True` and supply the revision for annotation edits and canvas gestures. Refresh after each change. A dialog can produce a `pending` response. Check current state before continuing.

## 21.5 Control discovery and interaction

With actions enabled, list the tabs, switch to the first one and inspect visible controls. Use the current list of choices to select the intended index. The `tabs` field shows a control’s location. If `verbs` is empty, check the active tab, enabled state and dialogs.

```python
tabs = request("controls", query="command_mode_tabs")["command_mode_tabs"]
print(list(enumerate(tabs["choices"])))
state = request("state")
request("control", name="command_mode_tabs", verb="index",
        value=0, revision=state["revision"])
print(request("controls", visible_only=True, limit=10))
```

For **Script**, select the **File** tab, send `click` to `script_btn` and read `controls` again. The range field, export button and cancel button are `script.ranges`, `script.export_btn` and `script.cancel_btn`. Export writes files. Inspect `state.script` for progress and results. Canvas tools, custom dialogs and multi-step tasks depend on the current mode. A control count cannot establish coverage of all operations.

## 21.6 Editing and verifying a single annotation

Use a project copy. **Pause** on a frame with exactly one box and room to its right. This example shifts its centre 0.25 pixels to the right and reads it back. In a multi-object frame, choose a row explicitly by identity and `_review_uid`. A revision check detects document changes. Also check the frame, selection and active tool.

```python
before = request("state")
if before["playing"] or before["busy"] or before["dialog"]:
    raise RuntimeError("Pause and finish the current operation first.")
page = request("annotations", start=before["frame"])
if page["total"] != 1:
    raise ValueError("For this example, choose a frame with exactly one annotation.")
row = page["rows"][0]
uid = row["_review_uid"]
box = {key: row[key] for key in ("x", "y", "w", "h")}
box["x"] += 0.25
result = request("update_box", uid=uid, box=box, revision=before["revision"])
if result.get("result") is not True:
    raise RuntimeError("Inspect the project before continuing.")
after = request("annotations", start=before["frame"])
print(after["rows"][0]["x"])
```

After checking the result, ensure no intervening edit occurred, undo in the GUI and reread the frame. For automation, use `request("undo", revision=result["revision"])` to undo the latest action. Undo follows the active tool’s history and cannot target an arbitrary earlier change. The single-row `edit` tool takes `revision`, `kind` and the following arguments.

| `kind` | Arguments |
| --- | --- |
| `add` | `frame`, `track_id`, `label`, `box` |
| `delete` | `uid` |
| `class` | `uid`, `label` |
| `set_id` | `uid`, `track_id` |
| `update_box` | `uid`, `box` |

Read `pose_json` and `_review_uid` from `annotations`. Use the latest revision for `edit(kind="pose", uid=uid, node="head", action="place", x=120, y=80, revision=revision)`. Use finite decoded pixel coordinates, including positions outside the frame. Use `move` for an instance translation or `remove`, `occlude`, `restore`, `lock` and `swap` for point operations. Verify with a fresh read and `undo`.

Use `project(section="roi")` for the current region. Reveal `roi.geometry` via `control`, supply a complete `annotation-reviewer.roi` v1 JSON string, click `roi.apply` and read it back. Alternatively use `roi.draw` with `canvas` gestures. File dialogs require local selection. Set `roi.kind`, `roi.count` and `roi.scale_percent`, then activate `roi.fit`. Open `roi.settings_btn` to adjust `roi.search.*` and save with `roi.search.ok`. Check `jobs` for search and import status. Search completion leaves a preview. Select via `roi.slot` and `roi.cycle`, then click `roi.use` to append or `roi.discard` to cancel.

For a swap use `edit(kind="pose", uid=uid, node="left_tip", action="swap", other_node="right_tip", revision=revision)`. Supply original keys from `pose_json.nodes`. Both points must be unlocked on one instance and at least one must have coordinates. Raw candidates and skeleton links stay intact.

Choose a point in **Edit** → **Pose** and click **Style**. Check the styles with `project(section="pose_styles")`. Read the point definitions with `project(section="pose_profiles")`.

Discover `pose.style_btn`, `pose.definitions`, `pose.links` and `pose.arrow_btn` via `controls`. Use `control` with `cell_control` on `pose.setup.table` to edit roles and display names. Rows and columns start at zero. The model key is read-only. Apply via `pose.setup.save`. After drawing with `roi.snap`, use `roi.cycle`, `roi.use` or `roi.discard` when candidates appear.

## 21.7 In-process calls

Given an existing main window, read working state on the GUI thread. See [Video Ch. 8, Lesson 15 · 22:41](https://www.youtube.com/watch?v=PBQZhfKY66g&t=1361s).

```python
api = window.reviewer_api
print(api.capabilities())
state = api.call("state")
page = api.call("annotations", start=state["frame"], limit=25)
```

From a worker use the Future returned by `api.submit("state")`. Wait only off the GUI thread. The in-process call `api.call("snapshot", history=True)` returns an independent analysis snapshot. See [architecture](../ARCHITECTURE.md) for extension and headless testing.

## 21.8 Built-in AI assistant

Click **AI** immediately to the left of **Open Boutlist**. The chat opens on the right. Drag its title bar to dock it elsewhere or double-click the title bar to float it. Expand **Settings** to choose the provider and permissions, then collapse the settings to leave more space for messages. The assistant uses the shared operations directly and can run with MCP off. Closing the dock stops the current request and keeps provider preferences. Floating or docking it preserves the conversation. See [Video Ch. 8, Lesson 13 · 19:40](https://www.youtube.com/watch?v=PBQZhfKY66g&t=1180s).

Your messages appear in blue on the right. Replies and edits appear on the left. Match edits to **History** by time, operation, ID and frames. Expand **Details** for the original timestamp, tool activity, request counts, text character counts and timings. Character counts cover message text only and cannot determine billed tokens. HTTP providers can supply a public `reasoning_summary`. Otherwise, the status shows the current stage.

Choose **Test** beside **API key** to send a short message to the selected model. Check the result in the conversation. The test excludes project data and may incur a charge. For a 401 response, check the endpoint and key. For a model error, verify its ID and your account access. **Codex** uses a signed-in local executable. The key and test controls are disabled. Use **Refresh** to list models, then send a read-only question to verify the connection.

Press `Ctrl+Enter` to send or `Enter` to start another line. Replies support Markdown headings, lists, tables and code. The time below a message marks its completion. **Waiting for approval** still requires a decision. Choose **Apply once** to approve the pending action or **Stop** to cancel it. Earlier actions remain in effect.

For example, check region numbers with `project(section="roi")` before calling `roi(region=1, geometry={"center":[660,444], "radius":328})`. Coordinates and radii use source pixels. Only existing unlocked static regions can be adjusted. Annotations stay in place. Read the ROI again to verify the change, then save the annotations if needed. External calls require the current revision as described in 21.4.

### 21.8.1 Model and reasoning effort

Select a **Provider**, verify the address and enter an API key if needed. Click **Refresh** beside **Model**, select an entry or type the exact model ID. Refresh requests the model list. Some gateways require manual entry. For Codex it starts a temporary local process, reads the models and effort levels available to the signed-in account, then exits. Reviewer caches this list.

**Provider default** omits the reasoning effort parameter. For Codex the menu follows the selected model's advertised levels. For example, select `gpt-6.3-astra` with Low (low), or `gpt-6-luna` with Extra high (xhigh), when available. Other providers show protocol options that individual models may reject. Return to the default in that case. **Reply language** can follow the question, Simplified Chinese or English.

### 21.8.2 Connection methods

| Provider | Setup |
| --- | --- |
| OpenAI compatible | Chat Completions, compatible gateways, vLLM and llama.cpp. For example, use `http://127.0.0.1:8080/v1` and the model ID served locally. |
| OpenAI Responses | Calls `/responses` with `store=false`. Supports images and public summaries returned by the service. |
| Anthropic Messages and Google Gemini | Use native `/messages` and `generateContent` respectively. For Gemini enter the model ID without `models/`. |
| Ollama, Ollama native and LM Studio | **Start** the local server and load a model. Ollama uses `11434/v1` for compatibility or `11434/api` for native requests. LM Studio defaults to `1234/v1`. Refresh or copy a model ID from the server. |
| Regional providers | Presets include DeepSeek, MiMo and its CN, SGP and AMS Token Plan endpoints, Qwen, GLM, GLM Coding Plan, Doubao, MiniMax, MiniMax Global, Hunyuan, Qianfan, Baichuan, ModelScope, Qiniu and SiliconFlow. **Match** the key to the region, plan and model. |
| Other hosted services and gateways | OpenCode Go, OpenRouter, xAI, Groq, Mistral, Cerebras, Perplexity, Together AI, Fireworks AI, Hugging Face and Poe use compatible interfaces. Check the terms of the chosen plan. |
| Codex and Claude Code | Install and sign in to the CLI. A blank model uses the CLI default. Codex searches PATH and the Windows app registration. You can also supply an executable path. Claude Code uses text mode with `-p`. |
| Harness | A trusted executable reads a UTF-8 JSON message array from standard input, writes one reply to standard output and exits. It selects its own model. |

HTTP services must support non-streaming requests. Use HTTPS for remote addresses or HTTP on loopback. CLI entries require executables. Batch files and shell commands are unsupported. Provider profiles in local `settings.ini` retain the address, model, effort, language and action and image permissions. Keys are scoped to provider and address. Windows uses per-account DPAPI. Other platforms store keys in plain text. Clear a key at the original address to remove it. Keep the file private. See [Video Ch. 8, Lesson 11 · 15:57](https://www.youtube.com/watch?v=PBQZhfKY66g&t=957s).

### 21.8.3 Action permissions and image access

Choose one of **Read only**, **Ask first** (initial default) and **Auto**. Auto applies operations directly. Some file operations cannot be undone. Turn off **Allow video and window images on request** to prevent image requests. Codex and HTTP providers support up to 16 images per turn (long side up to 2048 pixels) with a compatible model. Claude Code and Harness use text only. **Stop** cancels pending operations. Use **History** for completed edits. External MCP has independent permissions. See [Video Ch. 8, Lesson 12 · 18:08](https://www.youtube.com/watch?v=PBQZhfKY66g&t=1088s).

The initial message includes a snapshot of the frame, analysis boundaries, selection and revision. The model may request paths and unsaved data. It requests one tool per reply, for example `{"tool":"scene","arguments":{"limit":20}}`. Reliability depends on following this text protocol. Each turn allows up to 64 requests, each with a timeout of 120 seconds or 180 seconds for Codex. A successful single edit with `"finish":true` can display a new History command directly.

On a copy try “Delete the part of track 15 before the start frame.” If analysis starts at frame 866 this targets frames 1–865. Seeking leaves an explicit range valid. A revision change triggers a recheck. Canvas actions and tracking points require the intended frame.

| Control | What to do and check |
| --- | --- |
| **Reviewer assistant**, **Reuse Codex server for 2 min after each reply**, **Local MCP access** | The assistant can reuse the Codex process briefly. Check local read and write permissions separately. Reusing a server does not grant edit access. |

The simulated connection below separates a record query from a seek request. A rejected seek leaves the frame unchanged. After approval, verify the destination on the timeline.

![Fig 21-1](../figures/Fig_21-1_assistant-permissions.png)\
*Fig 21-1 The read-only query on the left checks frames 287–289 without moving playback. On the right, check the action and target frame before approval.*

![Fig 21-2](../figures/Fig_21-2_guide-assistant-jump.png)\
*Fig 21-2 After approving the jump, compare the reported result with frame 287 on the video.*

### 21.8.4 Session history and search

- **Reuse Codex server** is enabled by default. The first message launches `codex app-server` over stdio. Subsequent requests send only new content. The process exits after 120 seconds of inactivity following a reply, on **Stop**, when the dock closes or when the project or provider changes. Turning off reuse runs `codex exec --ephemeral` per request. Both operate independently of the desktop window. `codex_https_only` applies to temporary requests. Saved threads use the built-in `openai` provider.
- **Save chat for this project** is a per-provider preference. For a project with a file path, finished turns save local text under `reviewer-chats` in the application data directory. Project, endpoint, model and connection mode separate records. Up to 200 display entries and 11 exchanges are retained. Choose the setting before starting. Clear chat deletes the active local record. Disabling saving leaves previous records in place.
- With saving and reuse both on, Codex also saves its own thread, which can include project summaries, tool results and images. Reviewer can resume the thread after closing or going idle. The desktop app may show `Current state` and JSON tool requests. To operate Reviewer directly from the desktop client, connect MCP as in 16.2. Clearing the dock does not erase Codex records.
- Other calls and new threads use up to six recent exchanges, limited to 1,800 characters per message. Configured retrieval reduces this to the three most recent exchanges. For earlier context, click **Embeddings**, enter a separate endpoint, embedding model ID and key, and enable **Search earlier chat**. Supported formats include OpenAI compatible, SiliconFlow, Qwen, GLM, Volcengine, MiniMax, Google Gemini, Ollama native and LM Studio.
- Retrieval is off by default. After three exchanges, the embedding provider receives up to 37 earlier same-project exchanges (240 characters per question and answer) and up to 512 characters of the new question. Vectors are cached in memory. Up to two matches with cosine similarity of at least 0.45 are included as reference. Images and full annotation databases are excluded. Changing projects clears the cache. Existing Codex threads skip retrieval. Search failures fall back to recent messages. Verify edits against current data. See [Video Ch. 8, Lesson 16 · 25:35](https://www.youtube.com/watch?v=PBQZhfKY66g&t=1535s).

## 21.9 Images, coordinates and data volume

Start with `scene` for the current frame or filter by `track_id`. Read rows according to `columns`. Box centres x and y, width and height use source pixels rounded to two decimal places. Use `annotations` for measurements and exact edits. Request a crop via `image` for occlusion, orientation or identity. PNG preserves small labels and lines. JPEG can reduce transfer size for photographs. Model usage also depends on pixel dimensions, detail settings and the model.

The default `layer="canvas"` includes overlays. Its `crop=[left,top,width,height]` uses logical canvas pixels. Cropping precedes proportional resizing with `max_side`. The returned `size` is the actual image width and height. Map image pixel `(u,v)` to `(left + u*width/size[0], top + v*height/size[1])` for `canvas` with `space="widget"`. Request a fresh image after zooming, panning, rectification or changing frames.

Use `layer="source"` for a paused frame without overlays. Its crop and the mapping above use source pixels, matching `scene`. If there is no matching decoded frame in the cache, pause and seek again.

`canvas` supports `hover`, `wheel_up` and `wheel_down`. Add `modifiers=["ctrl"]` to zoom. `shortcut` sends application keys such as `Escape`, `Return` or `Left`. Use the `control` verb `reveal` to navigate tabs, then check `visible`, `enabled` and `verbs`. Use `menu` with a listed numeric index. Tables support `select_many`, `set_cell` and `check_cell`. Table viewports, the timeline and the tracking template preview support `pointer`. Use `surface_size` for coordinates and pass `points`, `button` and related options inside `value`.

For embedded combos, numeric inputs, checkboxes and text fields, inspect each row's `editors` in `table`. Show the page and use the actual column and available `verbs` with `control`. For example, `verb="cell_control", value=[0,5,"index",1]` selects the second choice in the first row and sixth column. Read back by column number. Locked fields and passwords cannot be changed.

After opening a **Boutlist** fill or scale guidance menu, read `controls` again. Use `menu` with a listed index on that popup or `dismiss` to close it. If the preceding request returned `pending`, inspect the menu and state before retrying. Handle native file pickers, overwrite prompts and permissions locally.

## 21.10 Range edits and trajectories

Use `open_file` with an absolute local path and `video`, `annotation`, `manual`, `boutlist` or `review_queue`. Normal confirmations still apply. `edit_range` supports `set_id`, `class`, `delete`, `swap`, `add`, `update_box` and `interpolate` over an inclusive interval for one ID. Reassign an ID to split a track or join non-overlapping parts. Use `new_id` for the second ID in a swap. Add with `label` and `box` only when the ID is absent throughout. Box updates affect existing rows. Interpolation fills only bounded gaps within the selected interval. `tracking` supports manual start, point, delete, undo, redo, pause, finish and cancel.

`save_as` starts Save As for a new local `.sqlite` file in an existing folder. This can change the active save target. Work on a copy, finish indexing and any preview or tracking session, and check `state.saving`, the status message and the output file. Local confirmations still apply.

**Pause** on a copy of the project. Choose a track with at least two positions. Use the current interface range or clear explicit ranges and specify `start` and `end` in `preview`. Inspect `points`, `anchors` and `space` in `trajectory_state`. Use camera-compensated coordinates for `reference` and original pixels for `source`. Supply the current `version` when moving an anchor or a handle. Choose `point`, `incoming` or `outgoing`. Preview operations include `add`, `remove`, `move`, `draw`, `smooth`, `transform`, `redistribute`, `undo` and `redo`. Wait for `busy` to clear after asynchronous edits. Use `apply` to commit to working annotations or `discard` to drop the draft. Verify the rows before saving.

For a single anchor or handle, `trajectory(kind="move",space="source")` converts source pixels using that frame’s camera transform. The default `space="preview"` uses preview coordinates. Re-read the edited frame and its neighbours after applying. Compare the annotations with the original after undo.

A `preview` starts in **Edit**. To set a transform pivot, switch `trajectory.tool` to **Transform** using its `index` after starting the preview. Activate `trajectory.pick_center` and send one `canvas` point on the paused frame. Check the coordinates before applying the preview. For checkable menus, `menu_checked` maps available item indices to their checked states. Read the menu again after a change.

This read-only example prints the first three boxes, preview state and image dimensions without printing encoded image data.

```python
from scripts.reviewer_mcp import request

scene = request("scene", limit=3)
print(scene["columns"], scene["boxes"])
print(request("trajectory_state", limit=3))
thumb = request("image", format="jpeg", max_side=512)
print(thumb["frame"], thumb["overlay_frame"], thumb["size"])
```

## 21.11 Tracking, import and replay

- Inspect visible names with `controls` before calling `control`. In Tracking, `tracking.box_mode` uses indices 0–5 for **Fixed box**, **Previous box**, **One point**, **Multiple points**, **Pts + auto box** and **Reuse pts + box**. `tracking.point_method` uses 0–2 for Linked, Separate and Model. Open `tracking.point_set` to configure nodes. Use Alt plus a `canvas` click at decoded source coordinates, check the pending marks, then use `tracking.finish` and verify the committed rows.
- `open_file(kind="import", path=...)` opens the import dialog. Open the video and wait for indexing before importing BORIS. Check `pose.boris_observation`, set `pose.boris_alignment` to 0 for time or 1 for frame index, then click `pose.convert` to load a read-only reference.
- Open **Event types** and click `events.types.match_boris`. Set `events.boris.mode` to wildcard (0) or regular expression (1) and enter the original behavior name pattern in `events.boris.pattern`. Verify the selection, choose `events.boris.target` and click `events.boris.assign`. Check the count, click `events.boris.apply` and verify native events with `project(section="events")`.
- For paired points, switch `events.boris.tabs` to index 1. Set `events.boris.pair_mode`, `events.boris.pair_target`, `events.boris.start_pattern` and `events.boris.end_pattern`. Inspect the frame ranges and skipped points in `events.boris.pair_table` before applying.
- To split states, set `events.boris.tabs` to index 2. Set `events.boris.split_mode`, `events.boris.split_pattern`, `events.boris.split_start` and `events.boris.split_end`. Check `events.boris.split_table` before clicking `events.boris.apply`.
- Launch `python -m app.launch --replay edits.zip --replay-step 1` to inspect a saved edit. For sequential GUI operations, run `python docs/tutorials/record.py --steps steps.yaml`. Add `--output demo.mp4` to record. Each step waits for work to finish. Declare `wait_for: dialog_open` for steps that leave a dialog open. A failure or timeout stops the sequence. See the [tutorial runner](../tutorials/README.md) for JSON/YAML and confirmation examples.

## 21.12 Batch operations, tasks and verification

**Stopping a task.** Press `Esc` in the working window. Batch inference follows the queue stop controls. The status `cancel_requested` acknowledges the request. Wait for the final status before reusing an output name. Let a regular project save finish once the database write has begun.

**Clip and index tasks.** Call `source_edit` from Python or MCP with `kind="open"` to display the editor. For `match` pass `target`, `source_frame`, `target_frame` and `search_frames` (zero scans all). Poll `jobs(job_id=…)` for progress, `target_frame` and `offset`. After checking the beginning, middle and end, pass `target`, `offset` and a new `output` to `align` for SQLite only. Use `clip` to save video with the current selection rules. `build_indexes(videos=[…])` writes indexes beside videos. Actions require permission and a current `revision`. Request `cancel_job` and poll for a terminal status. See [Video Ch. 8, Lesson 09 · 13:52](https://www.youtube.com/watch?v=PBQZhfKY66g&t=832s).

Use the latest `state.revision` for each external write. Query `request("tools")` for parameter types. Use this example on a temporary copy after checking IDs and frames. A batch prepares 1–128 independent `edit_range` edits against one starting state and creates one undo entry. Split overlapping ranges for the same ID, including swap and rename targets, into separate calls and refresh state between them.

```python
state = request("state")
result = request("batch", revision=state["revision"], operations=[
    dict(kind="delete", track_id=15, start=1, end=12),
    dict(kind="delete", track_id=16, start=1, end=12),
])
print(result)
```

- Inspect counts and any `verified` field in `checks`. When only counts are available, read `annotations`. Wait for background work before checking. After a timeout inspect state before retrying.
- Read `project(section="event_types")`. Use `events` with `add/update/delete` and inclusive frames. Refresh the zero-based index from `project(section="events")`. For `camera` enable compensation, pause on the source frame and use `anchor/move/delete`. Slots start at zero.

Optional `event_kind` accepts `auto` for frame-based classification, `interval` to retain single-frame states, or `point` for equal endpoints only. Omitting it on update preserves the current override.
- Use `scale` with `begin`, `add`, `move/insert/delete` or `length` (in `length_cm`). Both `bar` and `point` are zero-based. For insertion and length, `point` identifies the segment. Use source pixels. **Review** `project(section="scale_draft")`, use `undo/redo` and finish with `apply` or `cancel`. For table headers use `control` with `header` and pass `axis` (`horizontal/vertical`), header-local pixel `points` and optional `double`.
- `save_as` accepts new CSV paths. Use `registered=True` for calibrated coordinates. `export_video` uses current settings for a new MP4. Supply absolute local paths in existing directories. For `inference` choose `single` with current settings, `pause/stop_single` for a single job or `queue` with a `videos` list followed by `start/stop` for the batch.
- `jobs` lists recent tasks and the batch queue. Poll `jobs(job_id=...)` to check one job. `cancel_job` requests cooperative cancellation. Check final status again. Stopping chat leaves submitted actions in place. For saves, video exports and single inference with a job ID the assistant polls locally for up to 15 seconds. Use the ID to check longer jobs again. For `not_started` inspect local prompts and settings.
- **Pause** and use `image(frames=[10, 20, 30])` for an ordered sheet of 1–12 labelled source frames without seeking. Read positions from `annotations`. For supported lists without an explicit limit the assistant reads up to about 150 items or 12,000 characters at a time. Look for `next_offset`. Use the internal `page(offset)` helper for results longer than 32,000 characters. External MCP tools have their own paging parameters. The assistant keeps up to 40 exchanges in the current project for context selection.

## 21.13 Review queue startup options and Python calls

For the review panel and queue status updates see [Chapter 16](16_Boutlists_and_Review.md). Replace `Reviewer` in the commands below with the launcher from Section 1.3.1.

### 21.13.1 Startup options

```text
Reviewer --review-queue "data/review_examples.csv"
Reviewer --review-queue "data/review_examples.csv" --review-index 1
```

For example, from the current source project root, run the following to open the list in the sibling `review_examples` folder:

```text
python -m app.launch --review-queue "../review_examples/review_examples.csv"
```

A full path can also be specified, for example `--review-queue "E:\annotation_reviewer_gui\review_examples\review_examples.csv"`. Double-click an entry or use Prev / Next to open it.

**Review with a Boutlist**

```text
Reviewer --review-queue "data/review_queue.csv" --boutlist "data/field_boutlist.csv"
```

Reviewer treats the specified **Boutlist** as open and matches each queue entry to a unique row using its bout ID. The queue can omit `annotation_file` when the matched **Boutlist** row provides it. If both tables specify a file, the paths must resolve to the same annotation. Unmatched entries and file conflicts are disabled in gray. Hover over the row for the reason.

With an explicit `--boutlist`, **Save** also synchronizes changed Markers fields such as **Capture**, Victim and nest coordinates, and verifies that the annotation file still matches the chosen row. **Verify** and **Verify review status before saving** are also available when the queue opens from annotation paths alone. In that case, verification fields can be written if exactly one row in the configured **Boutlist** resolves to the open annotation file. Otherwise the dialog explains why they cannot be saved. Normal / Fixed / Pending stay in the queue CSV; verification answers stay in the **Boutlist**.

Placing `review_queue.csv` in the source root or alongside the executable also enables it automatically at startup. Explicit arguments take priority; this window is not shown when neither a file nor arguments are present. Indices start at 0. On macOS, the default list location is the application's writable data directory.

Verification navigation **does not require Boutlist**. Without preparing a queue CSV, the annotation, video, and verification target can be specified directly:

```text
Reviewer "data/annotations.sqlite" "data/video.mp4" --review --start 100 --end 150 --ids "4,5"
Reviewer --annotation "data/annotations.sqlite" --video "data/video.mp4" --trk "data/manual.trk" --review --start-frame 100 --end-frame 150 --ids "4,5"
```

`--start` / `--start-frame`, `--end` / `--end-frame`, and `--ids` also enable verification mode. Start and end frames are 1-based; IDs can be separated by commas, semicolons, or spaces. This mode opens a verification panel with one target and sets the shared Range and IDs to the specified values. Because no queue CSV exists, Normal / Fixed / Pending statuses are retained only for the current session and no file is generated automatically. Use `--review-queue` to save these statuses. Use queue mode and direct target parameters separately to avoid conflicting inputs.

| Parameter | Function |
| --- | --- |
| `--annotation PATH` | Opens annotation SQLite / CSV |
| `--video PATH` | Opens a video |
| `--manual-track PATH` / `--trk PATH` | Opens manual trajectories |
| `--raw-cache PATH` | Mounts a raw inference cache |
| `--review-queue PATH` | Opens the complete review queue; cannot be combined with direct file arguments |
| `--boutlist PATH` | Opens and binds the specified **Boutlist** for queue or direct-target review |
| `--review-index N` | Initial list entry, with indices starting at 0 |
| `--review` | Creates a single-target verification panel for directly specified annotations |
| `--start N` / `--start-frame N` | **Start** frame; defaults to 1 |
| `--end N` / `--end-frame N` | **End** frame; defaults to the start frame |
| `--ids TEXT` | Selects target **IDs**; enclose multiple **IDs** in the same pair of quotes |

### 21.13.2 CSV fields and application calls

A standalone queue needs `annotation_file`. Existing queues can use the old `detection_file` or `detection_csv` headers. With a **Boutlist**, an entry can supply a bout ID and use the annotation path from its matched row.

| Field | Contents |
|---|---|
| `trial_id` or `bout_id` | Experimental segment identifier |
| `start_frame`, `end_frame` | **Target** frame range, starting at 1 |
| `kind`, `reason` | Chinese kind and specific reason for verification |
| `phase`, `status` | Phase and verification status |
| `track_id`, `other_track_id`, `target_ids` | **IDs** to select; `target_ids` accepts comma, semicolon, or space separators |
| `annotation_file`, `origin_video_file` | **Annotation** and video paths, absolute or relative to the CSV |
| `manual_track_file` (or `trk_file`), `raw_cache` | Optional manual trajectory and raw cache paths, also resolved relative to the CSV |

CSV uses UTF-8 and supports a BOM. Extra columns are preserved when reading and writing back. The application does not automatically translate English reasons in arbitrary older lists; new lists should enter `kind` and `reason` directly in Chinese.

Call from an already running Reviewer main window (must run on the GUI thread):

```python
from app.review_launch import open_review_queue
dock = open_review_queue(window, queue_path, index=0, boutlist=boutlist_path)
```

This interface replaces any existing verification window while retaining normal annotation loading, saving, and undo functionality. External analysis programs can invoke it through startup parameters without copying experimental analysis code into Reviewer. The source entry point, automatically discovered lists, and compiled entry point share the same module.

To navigate directly to a target from the current application without a queue panel, call:

```python
from app.review_launch import open_review_target
opened = open_review_target(window, {
    "annotation_file": "data/annotations.sqlite",
    "origin_video_file": "data/video.mp4",
    "start_frame": 100,
    "end_frame": 150,
    "target_ids": "4, 5",
})
```

An `opened` value of False indicates that the normal save / tracking completion prompt was canceled; this Python interface raises an exception for invalid files or parameters. IDs absent from the annotations are not selected, and entry details show the IDs actually selected. Explicitly providing `origin_video_file` in the list is recommended; otherwise, Reviewer's automatic corresponding-video settings and lookup procedure are used.

The Python API for normal opening is `open_documents(window, annotation=annotation_path, video=video_path, manual_track=manual_path, raw_cache=cache_path)`, also imported from `app.review_launch`. It does not enable verification mode; provide only the source arguments that need to be opened.

Source locations: `app/review_launch.py` handles startup parameters and the public Python API; `core/review_queue.py` handles CSV and target validation; `ui/review_queue.py` handles the panel and navigation. The panel's default width is set only by `DEFAULT_QUEUE_WIDTH` in the latter file and is independent of the parameter panel's **Right panel W** in Display. Changing the source default requires recompilation; the panel boundary can also be dragged directly at runtime.
