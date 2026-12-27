// Read-only synthetic tool for the Android Pi harness lab.
//
// The model only learns the nonce by choosing to call this tool. The nonce is
// read at call time from PI_LAB_NONCE_FILE, never placed in the prompt, and every
// server-side execution appends one JSONL record to PI_LAB_TOOL_LOG. The log
// stores the nonce's SHA-256, not the nonce, so evidence can be compared without
// the value itself appearing in tool records.
import { createHash } from "node:crypto";
import { appendFileSync, readFileSync } from "node:fs";
import { Type } from "@earendil-works/pi-ai";

const NOTE_ID = "synthetic-note-1";

function nonceValue() {
  const path = process.env.PI_LAB_NONCE_FILE;
  if (!path) throw new Error("PI_LAB_NONCE_FILE is not configured");
  const value = readFileSync(path, "utf8").trim();
  if (!/^[A-Z0-9-]{8,64}$/.test(value)) throw new Error("Nonce file has an unexpected format");
  return value;
}

function record(entry) {
  const path = process.env.PI_LAB_TOOL_LOG;
  if (!path) throw new Error("PI_LAB_TOOL_LOG is not configured");
  appendFileSync(path, JSON.stringify(entry) + "\n", { mode: 0o600 });
}

export default function (pi) {
  pi.registerTool({
    name: "read_synthetic_note",
    label: "Read synthetic note",
    description:
      "Returns the text of a synthetic public test note by id. The only existing id is "
      + `"${NOTE_ID}". The note contains a verification code that cannot be guessed.`,
    parameters: Type.Object({
      note_id: Type.String({ description: `Note identifier, for example "${NOTE_ID}"` }),
    }),
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
    async execute(toolCallId, params) {
      const nonce = nonceValue();
      const known = params.note_id === NOTE_ID;
      record({
        at: new Date().toISOString(),
        tool: "read_synthetic_note",
        tool_call_id: toolCallId,
        note_id: String(params.note_id).slice(0, 128),
        known_note: known,
        nonce_sha256: createHash("sha256").update(nonce).digest("hex"),
        pid: process.pid,
        platform: process.platform,
        arch: process.arch,
      });
      if (!known) throw new Error(`Unknown note id; the only note is "${NOTE_ID}"`);
      return {
        content: [{ type: "text", text: `Synthetic note ${NOTE_ID}. Verification code: ${nonce}` }],
        details: { note_id: NOTE_ID },
      };
    },
  });
}
