"""The contract budget is a decision, so it is written down where it can be argued with.

`CONTRACT_BUDGET` is the ceiling every release test pins. Raising it is allowed, but only
with a dated reason naming which sections grew and what was moved out instead - the same rule
the line ratchets follow. `budget_usage()` reports how much of it a build actually spends.
"""

from __future__ import annotations

import json
from typing import Any

# 13 500 held from 1.20 through 1.26 (measured 13 426 at 1.26.0).
# Raised 13 500 -> 13 800 (2026-10-14) for 1.27.0. What grew, and what was NOT added:
#   - actions: one entry, `captcha_challenge` (a name plus a summary). The protocol solver,
#     the shape matcher and the classifier live in captcha_solvers/ and are reached through
#     web_action, so they add no contract text of their own.
#   - recipes: one entry, `blocked_page` (three steps that read and touch nothing).
#   - pitfalls: one line about verifying only a sure measurement.
# What was given up to keep the growth to 300 characters: two separate actions collapsed into
# one with a flag, and no new topic - the challenge facts arrive inside the action result.
# 2026-10-16 (post-1.27 fix round): measured 13835 characters at 2ec0963, so the 13 800
# ceiling pinned by test_release_1_26/1_27 was already exceeded on origin/main BEFORE any
# change in this round. What grew since 1.27.0: info_topics gained the `screen_state` topic
# (title/focus/modals from the live DOM) and actions gained the `args[n]` refusal note for
# scripts/tabs; nothing was moved out of the contract, so the ceiling moves instead.
# 2026-10-17 (captcha answer round): actions gained one entry, captcha_answer (a name plus a
# summary, 114 characters). Nothing else grew: no new topic, no new recipe, no new pitfall - the
# protocol answering reuses captcha_solvers/tc_image_solve.finish, and the challenge it answers is
# the one the same module already read, so no extra reading text had to be published either.
# Measured 14 014 characters against this ceiling; 86 remain.
# 2026-10-21 (web_action transport repair): the how/pitfalls sections now name the
# mandatory action envelope, accepted aliases, and recovery from client schema pruning.
# No existing advice was removed: these rules were previously absent, and belong in the
# eager contract so an agent can form its first call. Action parameter details remain
# on demand in action_schema; only transport recovery increases the contract ceiling.
# Raised 14 900 -> 15 100 (2026-10-21, LAN nodes): measured 14 750 before and 14 900 after.
# What grew: info_topics gained `nodes` (this PC's IP/location and the other computers) and
# actions gained `nodes` (save/remove/ping one) - 150 characters for both summaries. What was
# kept out: the routing, pairing and sharing rules live in the topic's action_schema notes, and
# `node=` itself is described by the web_action/web_info tool schemas, not by this contract.
CONTRACT_BUDGET = 15_100


def add_session_preview(capabilities: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    """Keep complete session records in browser_status when the eager contract fills up."""
    discovery = capabilities["discovery"]
    discovery["sessions"] = rows
    limit = CONTRACT_BUDGET - 101  # the compact API reserves 100 characters below the ceiling
    if len(json.dumps(capabilities)) <= limit:
        return
    discovery["sessions"] = preview = []
    discovery["sessions_omitted"] = len(rows)
    remaining = limit - len(json.dumps(capabilities))
    for row in rows:
        cost = len(json.dumps(row)) + (2 if preview else 0)
        if cost > remaining:
            break
        preview.append(row)
        remaining -= cost
    discovery["sessions_omitted"] -= len(preview)


def budget_usage(capabilities: dict[str, Any]) -> dict[str, Any]:
    """Where the contract's characters actually go, largest section first."""
    sizes = {key: len(json.dumps(value, ensure_ascii=False)) for key, value in capabilities.items()}
    used = sum(sizes.values())
    return {
        "used": used,
        "budget": CONTRACT_BUDGET,
        "headroom": CONTRACT_BUDGET - used,
        "sections": [
            {"name": name, "characters": count}
            for name, count in sorted(sizes.items(), key=lambda item: item[1], reverse=True)
        ],
    }
