// Generated from agent/targets/opencode/plugins/agent-mailbox.js. OpenCode V1 only.
// Messages between agent sessions (docs/agent-mailbox.md). NOT a guard: it hands this window's sessions their mail and
// does nothing until setup.sh or tools/agent-mailbox.py has registered the mailbox in .opencode/opencode.json.
// One export: OpenCode invokes every exported plugin factory.
import { createMailbox } from "../../tools/modding_harness/agent_mailbox.mjs"

export const AgentMailbox = createMailbox()
