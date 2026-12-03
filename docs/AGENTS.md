# Browser games from a CLI agent

**Never use OS-level input or focus calls.** Use Web Search Neo (WSN) to send keys and pointer events to your own browser tab. Leave the user's cursor, keyboard, active tab, and window focus alone. If a game needs focus, use WSN's `target_selector` to focus the canvas inside the page.

## Start WSN

Run these commands from the Web Search Neo checkout. With Python and Chrome installed, install the Python dependencies once.

```sh
python -m pip install -r requirements.txt
```

In one terminal, start your CLI daemon and wait for `READY 47811`. It keeps your MCP process and browser sessions alive between calls.

```sh
python scripts/mcp_cli.py serve --port 47811 --idle-timeout 0 --out-dir downloads/cli-game-01
```

To try the examples against the bundled game, start this loopback fixture server in another terminal. Use your assigned game URL for a real task.

```sh
python -m http.server 47812 --bind 127.0.0.1 --directory tests/fixtures/games
```

From a third terminal, connect to your daemon. Paste the `web_action` and `web_info` lines below into this prompt, one line per call.

```sh
python scripts/mcp_cli.py repl --port 47811
```

## Open your own session

```text
web_action {"actions":[{"action":"open","session_id":"game-01","profile_mode":"isolated","headless":true,"persist":false,"url":"http://127.0.0.1:47812/platformer.html"}]}
web_info {"topic":"game_probe","params":{"session_id":"game-01","sample_seconds":0.5}}
```

`isolated` gives this session its own Chrome profile. Use `"headless":false` on a fresh isolated session only when the user requests a visible Chrome window.

If the task explicitly calls for the user's existing Chrome, set up the companion and start a fresh session with this call. The companion opens a new background tab and routes input to it through CDP with renderer focus emulation. [Companion setup](../README.md#connect-your-already-open-chrome)

```text
web_action {"actions":[{"action":"open","session_id":"game-01","profile_mode":"current","url":"http://127.0.0.1:47812/platformer.html"}]}
```

## Keys and pointer

`tap` sends key down and key up in one call. Set `hold_seconds` to milliseconds divided by 1000 for a timed hold. `hold` sends key down and keeps it down across calls. `release` sends key up. The examples jump with W and move with A or D in the bundled platformer. Use the same key names for WASD on games that bind all four directions.

```text
web_action {"actions":[{"action":"press_keys","session_id":"game-01","target_selector":"#game","keys":["W"],"key_action":"tap","hold_seconds":0.05}]}
web_action {"actions":[{"action":"press_keys","session_id":"game-01","target_selector":"#game","keys":["D"],"key_action":"tap","hold_seconds":0.25}]}
web_action {"actions":[{"action":"press_keys","session_id":"game-01","target_selector":"#game","keys":["A"],"key_action":"hold"}]}
web_action {"actions":[{"action":"press_keys","session_id":"game-01","keys":["A"],"key_action":"release"}]}
```

Use the canvas `selector` and `rect` from `game_probe`. Pointer coordinates are CSS pixels from the viewport's top-left. The examples below land inside the fixture canvas. For coordinates measured in the last viewport screenshot, pass `"coordinate_space":"image"`.

```text
web_action {"actions":[{"action":"pointer","session_id":"game-01","pointer_action":"move","x":160,"y":140},{"action":"pointer","session_id":"game-01","pointer_action":"click","x":160,"y":140},{"action":"pointer","session_id":"game-01","pointer_action":"drag","x":160,"y":140,"end_x":260,"end_y":180,"duration_seconds":0.3}]}
```

## Games inside an iframe

Probe the host to find the frame's CSS selector in `iframes`. Pass that selector to the game probe and to each keyboard or pointer action inside the frame. Use coordinates from the frame's own probe. WSN maps its viewport coordinates to the host page.

```text
web_action {"actions":[{"action":"navigate","session_id":"game-01","url":"http://127.0.0.1:47812/iframe_host.html"}]}
web_info {"topic":"game_probe","params":{"session_id":"game-01"}}
web_info {"topic":"game_probe","params":{"session_id":"game-01","frame_selector":"#game-frame","sample_seconds":0.5}}
web_action {"actions":[{"action":"pointer","session_id":"game-01","frame_selector":"#game-frame","pointer_action":"click","x":160,"y":140},{"action":"press_keys","session_id":"game-01","frame_selector":"#game-frame","target_selector":"#game","keys":["D"],"key_action":"tap","hold_seconds":0.25}]}
```

## Inspect and close

Read `animation.fps`, `frame_health` and `console_messages` in the game probe. Use `console` for a separate log read. The screenshot response gives the PNG path under your daemon's `--out-dir`.

```text
web_info {"topic":"game_probe","params":{"session_id":"game-01","frame_selector":"#game-frame","sample_seconds":0.5}}
web_info {"topic":"console","params":{"session_id":"game-01","levels":["warn","error"],"limit":20}}
web_info {"topic":"screenshot","params":{"session_id":"game-01","mode":"viewport"}}
web_action {"continue_on_error":true,"actions":[{"action":"release_inputs","session_id":"game-01"},{"action":"close","session_id":"game-01"}]}
quit
```

If frames stall, check `frame_health` and use WSN's `unthrottle` or step mode where supported. In step mode, use `hold_frames` for a tap's duration. [Render modes and game input](playing-games.md)

Back in the shell, stop the daemon you started. Stop the fixture server from its own terminal when finished.

```sh
python scripts/mcp_cli.py stop --port 47811
```

## Use WSN from a Python script

A `web.py`-style helper can reuse the same daemon. Run this from the checkout while your daemon is live.

```python
from scripts.mcp_cli import send

def web(tool, **args):
    reply = send(47811, {"tool": tool, "args": args})
    if reply.get("isError") or reply.get("error"):
        raise RuntimeError(reply)
    return reply["content"]

print(web("web_info", topic="game_probe", params={"session_id": "game-01"}))
```

## Run agents in parallel

Give each agent its own CLI daemon port, output directory, and named session. For example, agent 2 can use port `47813`, output directory `downloads/cli-game-02`, and session `game-02`. Keep that port in every `send`, `repl`, helper, and `stop` call. Put a `session_id` in every browser action and observation. Close only your own session. For current Chrome, the companion bridge checks tab ownership per MCP process, so each agent needs its own CLI daemon.
