![Web Search Neo](docs/assets/web-search-neo-cover.png)

# Web Search Neo

**Chrome automation for AI agents over MCP.** Run the same browser checks
from different clients, replay a bug on another computer and export the
network trace for review. Use `web_info` to discover capabilities and
`web_action` to run a sequence of steps.

## Web Search Neo vs. Codex and Claude in Chrome

| Tool | Where it runs | Example workflows |
| --- | --- | --- |
| **Web Search Neo** | MCP clients with stdio support. Use isolated Chrome, a signed-in tab or [a paired computer on your LAN](docs/remote-nodes.md). | Version [JSON macros](docs/macro-scripts.md) alongside your app, run [regression checks and export HAR files](docs/site-checks.md), or [step through a WebGL game frame by frame](docs/playing-games.md). |
| [Codex in ChatGPT desktop](https://help.openai.com/en/articles/20001277-using-the-built-in-browser-in-the-chatgpt-desktop-app) | The built-in browser has its own state. The ChatGPT extension connects to your existing Chrome profile. | Review a local app alongside the agent, work across tabs and download files. |
| [Claude in Chrome](https://support.claude.com/en/articles/12012173-get-started-with-claude-in-chrome) | Chrome side panel, Cowork or [Claude Code](https://code.claude.com/docs/en/chrome). | Test a local app from the terminal, inspect console errors and network requests, or schedule a shortcut. |

**Google in Chrome is the only built-in search provider.** It needs no API key.
Search uses your signed-in Chrome when the companion is connected, otherwise
it opens an isolated browser. [Plugins](docs/extending.md) can add other providers.

## Quick start

Install Git, Python 3.13 (recommended) and Google Chrome 116+ for browser actions.
Python 3.10–3.12 are also supported. Clone the repository, then run the
commands for your platform from its root.

```sh
git clone https://github.com/NeoXider/web-search-neo.git
cd web-search-neo
```

**Windows (PowerShell)**

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts/make_mcp_config.py --print --require-python 3.13
```

**macOS or Linux**

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python scripts/make_mcp_config.py --print --require-python 3.13
```

The version check ensures that the checkout's `.venv` reports Python 3.13
before generating the configuration. For a compatible older Python version,
substitute its interpreter and matching `--require-python` value.
See [migrating an existing installation](INSTALL.md#migrating-to-python-313).

## Connect to LM Studio

1. Open the MCP configuration in LM Studio. For an empty configuration, paste
   the printed JSON. Otherwise, copy just the `web-search-neo` entry into your
   existing `mcpServers` object.
2. Use the generated `command`, `args`, `cwd` and interpreter environment.
   Preserve other custom environment values in the Web Search Neo entry.
   Replace or remove its old `__PYVENV_LAUNCHER__` according to the generated
   entry.
3. Save and restart the MCP server in the client. The client starts it over
   stdio. Call `web_info` with `{"topic":"capabilities"}` to check the connection.

## Example browser check

Start the bundled test site from the checkout in a separate terminal. Use `python3` on macOS or Linux.

```sh
python -m http.server 47812 --bind 127.0.0.1 --directory fixtures/beforeunload
```

Pass this to `web_action` to check for a heading and
the text “arrived”. The result includes `passed`, `failed` and
`failed_steps`. A successful run reports one passing step. Stop the test site with `Ctrl+C`.

```json
{
  "actions": [
    {
      "action": "test_run",
      "url": "http://127.0.0.1:47812/next.html",
      "session_id": "example-smoke",
      "steps": [
        {"step_name": "Landing page", "expect": {"selector": "h1", "text": "arrived"}}
      ]
    }
  ]
}
```

## Background rendering in current Chrome

On an already open, claimed `profile_mode: "current"` session, request an
opt-in 120-second background rendering lease. The companion requests ongoing
compositor frames without bringing the target window or tab forward.

```json
{"actions":[{"action":"unthrottle","session_id":"game","operation":"start"}]}
```

The result includes the lease state, expiry (epoch milliseconds), and genuine RAF measurements before
and after. Check `rendering_verified` and `still_throttled`: a granted lease does
not guarantee a particular frame rate. Older companions may return an error.
Use `operation: "status"` to check the lease, or `operation: "stop"` to release it
early. To renew it for another 120 seconds, explicitly request `start` again.
Closing the session detaches the debugger and releases the lease. Expiry also
limits a lease after an unexpected disconnect. Calling `unthrottle` without an
operation retains its original focus/lifecycle measurement behavior.

The same request can be sent with `scripts/mcp_cli.py repl`, or from another
terminal to a running `scripts/mcp_cli.py serve` that owns the session:

```sh
python scripts/mcp_cli.py send web_action '{"actions":[{"action":"unthrottle","session_id":"game","operation":"status"}]}'
```

## Safety notes

- Use an isolated profile for untrusted pages. Connecting the optional Chrome
  companion gives agents access to signed-in tabs. They can read page content,
  inspect traffic, submit forms and upload local files. Review sensitive actions.
- The `cookies` action uses Chrome DevTools. `get` can return cookie values,
  including HttpOnly cookies, across the browser profile. `set` writes cookies.
  Scope `clear` to a domain and optionally a name. The domain includes subdomains.
  Clearing without a domain, targeting a public suffix or matching more than
  five distinct hosts requires `confirm_clear_all: true`. This can sign you
  out of multiple sites.
- `web_info` can trigger maintenance. Listing tabs with `browser_tabs` may
  automatically reload an outdated Chrome companion.

[Installation and troubleshooting](INSTALL.md) · [Examples and reference](docs/reference.md) · [Changelog](CHANGELOG.md)
