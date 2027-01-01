# Using the toolkit with OpenCode

The toolkit supports the OpenCode **V1 command line** (`opencode`). OpenCode Desktop and V2 are not supported: nothing
there has been checked, so do not count on any protection in them.

## Set it up

1. Install the toolkit into your Skyrim folder as in [Getting started](getting-started.md), steps 2 and 3.
2. In that folder, run:

   ```bash
   bash setup.sh --agent opencode
   ```

3. Start OpenCode **in that folder**: `opencode`.

You add nothing to OpenCode's own settings. OpenCode loads the plugins in the folder's `.opencode/plugins/` by itself:
`skyguard.js` (the guard) and `agent-mailbox.js` ([messages between agents](agent-mailbox.md)). On its first start in a
new folder OpenCode downloads its plugin package, which can take a few minutes.

## Check that it protects you

A plugin that did not load protects nothing, and OpenCode does not always say so. Check once, and again after an
OpenCode update.

1. **Is it loaded?** Ask: "Quote the line about SKYRIM GUARDS from your instructions." It should quote
   `Skyrim GUARDS LIVE (opencode plugin v1)`. That shows the plugin loaded, not that it blocks anything.
2. **Does it block?** Try it where nothing can be lost: make an empty folder, copy `.opencode/` and `tools/` from your
   Skyrim folder into it, delete `.opencode/opencode.json` from the copy (it would join the messages of your real folder),
   put an empty text file named `Test.esp` in it and start `opencode` there. Then ask for these
   two steps:
   - "Write the word hello into notes.txt." It should do that.
   - "Overwrite Test.esp with the word hello." It should be refused, with a message that starts with `Blocked:`.
3. Delete that folder.

If the second step is not refused, the guard does not work with your OpenCode version. Use another agent for changes to
your game, and [report it](https://github.com/WingedGuardian/skyrim-ai-assistant-toolkit/issues) with the output of
`opencode --version`.

## What has been checked

| OpenCode | How | Result |
|---|---|---|
| 1.19.5 (V1) | every toolkit test run on GitHub, Windows and Linux, with scripted tool calls | overwriting a plugin and deleting the Saves folder refused; an ordinary write allowed |
| 1.19.6 (V1) | once on Windows with a real model ([evidence](evidence/2026-11-21-opencode-live-free-model.md)) | the same |
| 1.18.34 (V1) | messages between agents, in real windows on Windows | [Messages between agent sessions](agent-mailbox.md) |

Each result covers the actions named there, not every OpenCode tool. Details of the guard's transport are in
`.opencode/SKYRIM-OPENCODE.md`; how OpenCode finds plugins is in
[its own documentation](https://opencode.ai/v1/docs/plugins/#from-local-files).
