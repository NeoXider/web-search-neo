"""Static contract data; no browser runtime imports."""


_RECIPES = {
    "lookup": ["search {query}", "open {url}", "page_elements", "read the answer"],
    "visual_click": [
        "screenshot; note viewport_width/height",
        "scale the image point to viewport CSS x/y",
        "pointer {pointer_action: click, x, y}",
        "verify with fresh DOM/text",
    ],
    "macro": [
        "macro {op: list, project_root: auto}",
        "write <name>.json there with {{placeholders}}",
        "macro validate, then preview {variables}",
        "macro run {name, variables}",
    ],
    "macro_script": ["macro {op: run_steps, steps}: if/loops/waits; skill section=macro_scripts"],
    "existing_tab": ["browser_tabs", "attach_tab {tab_id}", "page_elements", "act"],
    # 1.27.0: name the obstacle before acting on it - captcha_challenge says what kind it is,
    # auto_fix dry_run says what the page itself asked for. Both read, neither touches.
    "blocked_page": ["captcha_challenge {page_url}", "auto_fix {dry_run: true}", "act on what it named"],
    "canvas_text": ["focus the canvas", "type_text {text, mode: 'keys'}", "verify via screenshot"],
    "lazy_page": ["page_elements (offscreen DOM included)", "scroll {delta_y: positive}",
                  "page_elements; offset until next_offset=null"],
    "game": [
        "open {url}", "game_probe (frame_selector, canvas rect)", "render mode=step",
        "input {key_actions/pointer_actions} or step {frames}", "screenshot between batches",
        "release_inputs, then render mode=normal",
    ],
    "fps_game": ["pointer_lock acquire", "look {dx, dy}", "wait_frames {frames: 2}",
                 "screenshot {wait_frames: 1}; frame_health if slow"],
    "release_check": ["security_report {url}", "secret_scan {url}", "api_report {session_id}",
                      "fix priority[] top-down, rerun", "perf_report {url}"],
    "form_regression": ["test_run {url, steps: [{fill}, {click, expect: {text}}]}", "skill section=testing"],
}

_PITFALLS = [
    "web_action(actions=[...]) is a JSON array of objects, EACH with action (aliases type/name/tool/command/op/operation/method; a genuine method/op/name stays the action's own parameter).",
    "Every action object needs an \"action\" key can mean client schema-pruning removed it: check web_action actions.items.properties.action, reconnect cached tools; action_schema lists an action's parameters.",
    "Noisy page: page_elements category='interactive', visible_only, role/text_pattern (filter before paging).",
    "web_action success=true is not task success: check every results[i].success.",
    "Never repeat a click or submit on verified=false/null or after a timeout: read the page first - it may have gone through. Only an observation repeats on its own, while the page asks to wait.",
    "Never guess optional names: call action_schema (timeout_ms does not exist).",
    "Selectors and screenshots go stale when the page changes: reread after it.",
    "Locators are plain CSS: never send ref: from page_outline or >>> to actions.",
    "Repeated text is not identity: match href/value/attributes, or click_text exact text + role.",
    "challenge_detected: a CAPTCHA blocks the page; use captcha, never hammer clicks.",
    # 1.27.0: captcha_challenge names the kind (slider / word_click / image_select / checkbox);
    # only a slider is measured here, so an unsure measurement must not be verified.
    "captcha_challenge says which kind it is and if it can be measured; verify only when sure.",
    "find low_confidence=true is guessing: re-query, do not click matches[0].",
    "Named owned sessions persist; persist=false opts out. Use current for the user's open Chrome; honor visible-surface requests.",
    "Parallel agents: own session_id each, agent_label on open; close_all scope='mine'.",
    "After reconnect, browser_status.session_directory gives name/page, profile/visibility and exact resume_action.",
    "Cuts are flagged (truncated/budget_truncated/has_more): continue at next_offset/next_seq.",
    "Stay in the background; show only when the user asks.",
    "render=step freezes the page until input/step; then release_inputs, render normal.",
    "Pointer x/y are viewport CSS pixels (iframe: frame_selector + frame-local x/y).",
]


_EXAMPLES = {
    "search": {
        "actions": [
            {
                "action": "search",
                "query": "free browser automation MCP",
                "engine": "chrome",
                "fallback": True,
            }
        ]
    },
    "input": {
        "actions": [
            {
                "action": "render",
                "mode": "step",
                "session_id": "game",
                "frame_selector": "#game-frame",
            },
            {
                "action": "input",
                "session_id": "game",
                "frame_selector": "#game-frame",
                "key_actions": [
                    {"key": "W", "action": "hold"},
                    {"key": "S", "action": "release"},
                    {"key": "SPACE", "action": "tap"},
                ],
                "pointer_actions": [
                    {"action": "hover", "x": 640, "y": 360},
                    {"action": "wheel", "x": 640, "y": 360, "delta_y": -240},
                    {"action": "move", "x": 20, "y": -5, "coordinate_mode": "delta"},
                ],
            },
        ]
    },
    "pointer_lock": {
        "actions": [
            {"action": "pointer_lock", "operation": "acquire", "session_id": "fps"},
            {
                "action": "input",
                "session_id": "fps",
                "pointer_actions": [
                    {"action": "move", "x": 400, "y": 0, "coordinate_mode": "relative"}
                ],
            },
        ]
    },
    "macro": {
        "actions": [
            {
                "action": "macro",
                "op": "validate",
                "name": "open-report",
                "project_root": "auto",
            },
            {
                "action": "macro",
                "op": "run",
                "name": "open-report",
                "project_root": "auto",
                "variables": {"url": "https://example.com/reports/2026-08-21"},
            },
            {
                "action": "macro",
                "op": "run_steps",
                "variables": {"items": ["a", "b"], "thumbnail": None},
                "steps": [
                    {"action": "open", "url": "https://example.com/form", "session_id": "job"},
                    {"action": "upload", "selector": "#thumb", "file_paths": ["{{thumbnail}}"],
                     "session_id": "job", "when": "thumbnail"},
                    {"action": "for_each", "items": "items", "as": "item", "steps": [
                        {"action": "fill", "fields": {"#tag": "{{item}}"}, "session_id": "job"},
                    ]},
                    {"action": "click", "selector": "#save", "session_id": "job", "expect": {"text": "Saved"}},
                    {"action": "wait_until", "timeout_seconds": 30, "steps": [
                        {"action": "read", "topic": "network", "params": {"session_id": "job"}, "save_as": "net"},
                    ], "test": "find(net, method='POST', url='~/api/save').status == 200"},
                    {"action": "return", "value": "{{find(net, method='POST').status}}"},
                ],
            },
        ]
    },
    "script": {
        "actions": [
            {
                "action": "run_script",
                "session_id": "s",
                "script": "return JSON.parse(localStorage.getItem('state'))",
            }
        ]
    },
}


# The contract carries the examples that answer a shape question the action list
# cannot: how a search call, a mixed input batch, a pointer-lock pair, and a
# script call are actually written. Every other example stays in _EXAMPLES,
# where action_schema serves it on request and it costs nothing until asked for.
_CONTRACT_EXAMPLE_NAMES = ("search", "input", "pointer_lock", "script")


# Requirements no Python signature can carry: these parameters have a default,
# so the schema calls them optional, yet the handler refuses the call without
# them. Left unsaid, the most-used action ("input") looks like it takes nothing
# and a small model learns the real contract only from a runtime error.
_RUNTIME_REQUIREMENTS = {
    "input": "at least one of key_actions=[{key,action}] or pointer_actions=[{action,x,y}]",
    "touch": (
        "points=[{x,y}] (swipe: end_x/end_y inside each point); release and cancel need "
        "none"
    ),
}
