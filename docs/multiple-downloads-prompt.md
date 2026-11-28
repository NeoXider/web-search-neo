# The "Allow multiple downloads?" prompt on agent tabs

**Status:** open, reported 2026-11-28.  
**Owner:** Neo current-Chrome bridge / companion.  
**Related:** `docs/beforeunload-prompt.md` (the other native browser prompt that used to freeze agent tabs).

Chrome raises a native confirmation when a page starts several automatic downloads in a row —
"Allow this site to download multiple files?" / "Разрешить несколько загрузок?" — or when a tab
with a `beforeunload` handler is closed ("Close site? Changes you made may not be saved" /
"Закрыть сайт? Изменения могут не сохраниться"). The second one is quieted for agent tabs since
1.31.1. The first one is still a browser-chrome prompt, and an agent cannot press Allow.

## Observation

On 2026-11-28 an agent session was attached to the user's own Chrome (`profile_mode="current"`,
tab `web.telegram.org/k/#@sellab_head`). A single `run_script` call created nine anchors with
`download` attributes and clicked them one after another to save nine JPEGs. Chrome showed its
multiple-downloads confirmation for that origin. The action itself returned success; the prompt
is not part of any action answer and is not visible through the tool surface.

This is the same failure shape as the 1.31.1 `beforeunload` defect: the browser waits for a human,
while the caller of a tool believes its command went through.

## Why the existing guards do not cover it

| Mechanism | What it handles | Why it misses this prompt |
| --- | --- | --- |
| `dialogs` / `install_dialogs` (`page_guards.py`) | `alert`, `confirm`, `prompt` through a page-side wrapper | The multiple-downloads permission is browser UI, not a JS dialog on the page; no wrapper on `window.*` can answer it. |
| `Page.javascriptDialogOpening` in the companion | JS dialogs and `beforeunload` | An automatic-downloads permission bubble is not delivered as a JavaScript dialog event. |
| `tabs.quietUnload` (1.31.1) | `beforeunload` on marked agent tabs | Deliberately scoped to `beforeunload`; downloads are out of scope. |
| `route_downloads` (`Browser.setDownloadBehavior`) | Download folder of a browser the server launched | `setup_owned` runs it only for owned browsers. In a borrowed current-Chrome tab downloads are never rerouted, and `downloads` answers: "its downloads go wherever that browser saves them." |

So in the mode where an agent most often works — the user's open Chrome — it can neither see the
prompt nor check the files through `downloads`.

## Impact

* A command that triggered N downloads can look successful while Chrome has only kept the first
  ones; the agent has no signal and may repeat the action, which raises the prompt again.
* The prompt stays in Chrome's UI until a human allows or denies it, so a later agent tab on the
  same origin inherits the decision or keeps being asked.
* Any "the agent must not wait for a person to click a browser dialog" guarantee is broken for
  this path; it is the same guarantee 1.31.1 established for tab close.

## Proposed scope of a fix

Investigate in this order; the first two are hypotheses to verify on a throwaway profile, not
claims about a working API.

1. **Owned browsers:** confirm whether `Browser.setDownloadBehavior` (already used for the folder)
   also suppresses the per-site multiple-downloads prompt. If it does, document it and add a
   regression that triggers several downloads in one call.
2. **Current Chrome:** have the companion grant the automatic-downloads permission for the origin
   on tabs it marked as agent-driven, scoped to that tab/origin and revoked when the tab is handed
   back. A tab the user opened and never handed to an agent must not be touched — the same
   boundary `tabs.quietUnload` uses.
3. **Minimum acceptable fallback:** if the permission cannot be granted from the extension,
   detect the prompt and answer with an explicit error that names it, instead of reporting a
   clean success with missing files. Never silently retry the downloads.

## Acceptance criteria

* Nine automatic downloads from an attached tab produce nine complete files with no permission
  bubble and no human click.
* The answer of the action (or `downloads`) says where the files landed, also in current Chrome.
* A tab handed back to the user gets its original automatic-downloads behaviour; a tab the user
  never handed over is unchanged.
* A regression test drives several downloads in a single call and fails on a permission prompt.

## Workaround until fixed

Trigger downloads one at a time with a separate user-visible click per file, or use an owned
Selenium session, where `route_downloads` already puts files in the session's own folder. If the
confirmation has appeared, ask the person to allow it once, then continue; do not re-run the
download batch blindly.
