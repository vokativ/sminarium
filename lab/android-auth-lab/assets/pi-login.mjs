// Headless Pi subscription login, using the same ModelRuntime.login path as Pi's /login.
// The credential is stored in $PI_CODING_AGENT_DIR/auth.json. Output is JSON lines and never
// includes tokens. Prompts are answered one line at a time on stdin. Select prompts take the
// headless method (device code or copy code).
//
//   pi-login.mjs <provider>            log in
//   pi-login.mjs --status              list stored credentials (provider, type, expiry)
//   pi-login.mjs --logout <provider>   remove a stored credential
import { readFileSync, writeFileSync } from "node:fs";
import { randomUUID } from "node:crypto";
import { createInterface } from "node:readline";
import { join } from "node:path";

const emit = (event) => process.stdout.write(JSON.stringify(event) + "\n");
const agentDir = process.env.PI_CODING_AGENT_DIR;
const [command, argument] = process.argv.slice(2);
if (!agentDir || !command) {
    emit({ event: "error", message: "usage: PI_CODING_AGENT_DIR=<dir> pi-login.mjs <provider> | --status | --logout <provider>" });
    process.exit(2);
}
const authPath = join(agentDir, "auth.json");

if (command === "--status") {
    let stored = {};
    try { stored = JSON.parse(readFileSync(authPath, "utf8")); } catch { /* no credentials yet */ }
    let valid = 0;
    for (const [provider, credential] of Object.entries(stored)) {
        const expired = typeof credential?.expires === "number" ? credential.expires < Date.now() : null;
        emit({ event: "credential", provider, type: credential?.type ?? null, expires: credential?.expires ?? null, expired });
        const hasToken = typeof credential === "object" && credential !== null &&
            (typeof credential.access === "string" && credential.access.length > 0 ||
             typeof credential.access_token === "string" && credential.access_token.length > 0 ||
             typeof credential.token === "string" && credential.token.length > 0 ||
             typeof credential.key === "string" && credential.key.length > 0 ||
             typeof credential.apiKey === "string" && credential.apiKey.length > 0 ||
             typeof credential.refresh === "string" && credential.refresh.length > 0 ||
             typeof credential.refresh_token === "string" && credential.refresh_token.length > 0);
        // An expired access token with a refresh token is still a sign-in: Pi refreshes it on its next run (seen 27 October 2026: the
        // status said "openai" was signed out, and a Pi task with that provider then ran and refreshed it).
        const refreshable = typeof credential?.refresh === "string" && credential.refresh.length > 0 ||
            typeof credential?.refresh_token === "string" && credential.refresh_token.length > 0;
        if (hasToken && (expired !== true || refreshable) && (!argument || argument === provider)) valid++;
    }
    emit({ event: "done", count: valid });
    process.exit(valid > 0 ? 0 : 1);
}

const lines = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
const headless = /device|copy|manual|headless/i;
const interaction = {
    notify(event) {
        if (event.type === "auth_url") emit({ event: "auth_url", url: event.url, instructions: event.instructions ?? null });
        else if (event.type === "device_code") emit({ event: "device_code", code: event.userCode, url: event.verificationUri, expires_in: event.expiresInSeconds ?? null });
        else emit({ event: event.type, message: event.message ?? null });
    },
    async prompt(prompt) {
        if (prompt.type === "select") {
            const choice = prompt.options.find((o) => headless.test(o.id) || headless.test(o.label)) ?? prompt.options[0];
            emit({ event: "select", message: prompt.message, chosen: choice.id });
            return choice.id;
        }
        emit({ event: "prompt", type: prompt.type, message: prompt.message });
        const next = await lines.next();
        if (next.done) throw new Error("stdin closed before prompt was answered");
        return next.value.trim();
    },
};

try {
    // Deep import: the package root also loads codemode/extension modules that login does not need.
    const { ModelRuntime } = await import(new URL("./node_modules/@earendil-works/pi-coding-agent/dist/core/model-runtime.js", import.meta.url));
    const runtime = await ModelRuntime.create({ authPath });
    if (command === "--logout") {
        await runtime.logout(argument);
        emit({ event: "done", provider: argument, logged_out: true });
    } else {
        // OpenAI's "Sign in with ChatGPT" identifies each installation by a stable UUID. Pi keeps it as
        // `deviceId` in its global settings.json (created on first use), so reuse or create it there.
        const getDeviceId = () => {
            const settingsPath = join(agentDir, "settings.json");
            let settings = {};
            try { settings = JSON.parse(readFileSync(settingsPath, "utf8")); } catch { /* no settings yet */ }
            if (!settings.deviceId) {
                settings.deviceId = randomUUID();
                writeFileSync(settingsPath, JSON.stringify(settings, null, 2) + "\n");
            }
            return settings.deviceId;
        };
        const credential = await runtime.login(command, "oauth", interaction, { getDeviceId });
        emit({ event: "done", provider: command, type: credential?.type ?? null, expires: credential?.expires ?? null });
    }
    process.exit(0);
} catch (error) {
    emit({ event: "error", message: String(error?.message ?? error) });
    process.exit(1);
}
