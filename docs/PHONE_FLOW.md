# The setup flow: from a spare phone to a signed-in host (draft, 22 October 2026)

**Status: the owner's answers of 22 October 2026 are in (section 8); still a draft, and nothing here is built.** It covers **setup and sign-in only** (the owner's direction, D28). What happens after setup (the home screen, folders and threads, follow-ups, the first task, the ACP client) is parked: the research and three design sketches are saved in flow-research/ and the owner will decide them later. It builds on [PHONE_CLIENT.md](PHONE_CLIENT.md) (pairing, sign-in API) and does not change it.

**Two apps (D39, 29 October 2026).** The flow below was drafted for one app with two roles. Since D39 there are two apps: the **host app** on the spare device and the **client app** on the daily phone. A step that comes before part 2 "Pair" is new: the user gets the client app, from the store QR the host app shows (D40: no page of ours; Android: Google Play now). What that step looks like, and what the client app asks on its first screens, is open (the client's scope is not decided). Where this document says "the app" it means the app of the device being talked about: the host app in parts 1 and 2 on the spare device, the client app on the daily phone.

Yardstick: what a laptop user would do (D15). A laptop needs no battery setup, no pairing and no sign-in screens, so everything below is the price of using a phone as the computer: keep it short, detect instead of asking, and never leave the user guessing.

## 1. Who, and the shape

The first user is **a curious person with a spare phone or tablet and their own subscription**, not necessarily technical, not necessarily using a terminal. They may already have the labs' own apps (ChatGPT, Claude, Gemini) on their daily phone.

The setup has four parts. The user holds the daily phone through all of them.

| Part | Where | What |
|---|---|---|
| 1 Prepare the host | the spare device | plug in, notifications, keep it alive (battery), screen lock |
| 2 Pair | spare shows, daily phone scans | QR plus typed code; "Connected" on both |
| 3 Sign in | the daily phone | one subscription at a time, in the browser where the user is already signed in |
| 4 Arrive | the daily phone | a short health view: is it connected, is each sign-in valid, is anything out of date |

**Strongly encourage doing the whole setup from the daily phone** (owner): that is where the browser sign-ins are. The spare device must still be touched for the Android dialogs only it can show; the daily phone then acts as the instruction card the user reads while tapping on the spare (owner, 24 October 2026: it is fine to do the first couple of steps on the host itself, to make sure the service works, for example the foreground service and any permissions it needs, and Developer options if we end up needing them).

## 2. Part 1: preparing the host (on the spare device)

Everything in this part is shown as a list that **ticks itself by detection** where the app can detect it, and by a "Check" button where it cannot. No "I did it" boxes.

| Step | What the user is told | Detected by | Evidence |
|---|---|---|---|
| Plugged in | "Keep this device plugged in. Charge limit (80 to 90 %) is kind to the battery if your phone has one." | battery state (not yet reported by `service`, to add) | Samsung and Pixel offer charge limits, no cross-maker API (onboarding research, section C) |
| Notifications | "So you can see when your agent is working or needs you." | `limits.notifications_enabled` | built (ALWAYS_ON_SERVICE) |
| Android may stop it | per maker steps, section 3 | `limits.ignoring_battery_optimisations`, `standby_bucket`, `background_restricted` | built; see the Pixel evidence below |
| Screen lock | recommend a lock; "no lock" only if nothing else of the user's is on it | `limits.device_secure` | built |
| Pair | QR on the spare | pairing result | PHONE_CLIENT section 3 |

Developer options is **not** a step on this list for now (section 3, "What we measured").

## 3. Battery and background limits (research of 22 October 2026 and a test on the Pixel Tablet)

**What we measured on the Pixel Tablet (Android 17, 22 October 2026).** Before the tests the tablet had "Disable child process restrictions" **on** (the property `persist.sys.fflag.override.settings_enable_monitor_phantom_procs` was `false`) and the app was **not** battery-exempt (`ignoring_battery_optimisations` false, standby bucket active, battery setting "Optimized"). With the owner's permission I switched the restrictions **on** and ran `repo` and `media` for all five harnesses, sampling the app's processes every 0.3 s: 10 of 10 runs passed with the restrictions on and 10 of 10 with them off; the peak number of child processes of one session was **9 with them off and 6 with them on**, against Android's cap of 32; Android tracked our children (`PhantomProcessRecord` entries in the log) and killed none. The toggle was put back as found (property `false`). Results: `background-limits-2026-10-22.jsonl`.

Then the app's battery setting, each state with Always on, the screen off and an hourly-style job (`always_on_test.py enable idle job`, 6 idle minutes): **"Optimized" (the default): all three PASS.** **"Restricted" (what Settings > App battery usage > Restricted does, simulated with the app op `RUN_ANY_IN_BACKGROUND` denied): FAIL.** Android stopped the foreground service while the screen was off, and the app's own health reported `state: degraded, degraded_reason: background_restricted`: **the app already detects this mode.** The "restricted" standby bucket could not be tested: opening the app moves it back to the active bucket at once, so it only matters after days without opening the app, mainly for a start after a reboot. **Correction, found later the same day:** the test did not put the app op back correctly. It wrote the mode `default`, and the tablet's app kept reporting `background_restricted` (Always on failing) until the mode was set to `allow`, the effective setting before the test. The fixed runner (`battery_states_test.py`, PR to follow) never writes `default`. The Pixel Tablet is back to normal and the Always on test passes again (22 October 2026). Results: `battery-states-2026-10-22*.jsonl`. Earlier: the 9 hour soak (screen off, on the charger) passed with the app not exempt from battery optimisation.

What this shows: **in these runs, one session at a time passed without Developer options (restrictions on and off, 10 of 10 each); on this tablet on the charger the default "Optimized" setting was enough and the exemption was not needed; the one setting to avoid is "Restricted", and the app can tell.** That is a measurement of repo and media tasks on one tablet, not a capacity guarantee: Android's cap of 32 is **one pool shared by all apps on the phone**, not an allowance of ours [INFERENCE for other loads]. What it does not show: other makers (Samsung, Xiaomi, OnePlus, Motorola kill apps in their own ways), battery-only use, several sessions at once (the cap counts every process of the app: a vendor remote-control session that runs for hours, or two sessions together, may approach it), or Android 12 to 16. The owner will get a Samsung to test. So the Android-settings row of Part 1 is: **tick green when `background_restricted` is false and the self-test passes; red with a one-line fix ("set Battery to Optimized or Unrestricted") when `degraded_reason` is `background_restricted`.**

**What each maker needs without Developer options** (research report 11; documented unless marked; steps are from vendors and dontkillmyapp.com, dated Feb 2025 to Oct 2026):

| Maker | Minimal steps | Risk | Evidence quality |
|---|---|---|---|
| Pixel, Pixel Tablet | Settings > Apps > the app > App battery usage > Unrestricted | low | documented; one user reports it reverting within days |
| Samsung (One UI 3 to 9) | Apps > the app > Battery > Unrestricted; same page: turn off "Remove permissions if unused" or "Manage app if unused"; Battery > Background usage limits: "Put unused apps to sleep" off, add the app to "Never auto sleeping"; Power saving and Adaptive battery off | medium | documented; observed freezes of foreground services on older One UI; Samsung is the most common maker in our second-hand market table |
| Xiaomi, Redmi, Poco | Apps > Manage apps > the app: Autostart on, Battery saver "No restrictions", "Pause app activity if unused" off; lock the app in Recents | high | dontkillmyapp rank 2; no 2026 measurement found |
| OnePlus, OPPO | App management > the app > Battery usage: allow background and foreground; Battery > Optimize battery use: Don't optimise; Auto launch on; Sleep standby off | medium to high | official manual (Jan 2024); settings revert after updates |
| Motorola | App battery usage > Unrestricted; some models Battery > App standby optimizer, Auto launch management | low to medium | one report of a kill after 1 h on Android 16 |

**What the app can show as a tick** (and what only the user can see): it can read the standby bucket, `ignoring_battery_optimisations`, background restriction and notifications, and it already records kills it can see (`last_outage`). It cannot read Samsung's sleeping lists, Xiaomi's Autostart or OnePlus's Auto launch (the user must look), and a killed child process leaves no record. So the Android-settings row is a **guide plus a real self-test**: the app runs a short background job and reports whether it ran on schedule (the model is dontkillmyapp.com's benchmark: executed versus expected ticks), then re-checks after the user changed the setting.

**Battery exemption request and Play:** send the user to the system exemption list (`ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS`, open to any app); the direct-request intent is a Play-review risk, and our case ("task automation") is the closest listed use. Not decided; see RELEASE_PLAN.md.

## 4. Part 2: pairing

As PHONE_CLIENT section 3 (QR, 5 minutes, one use), plus what the onboarding research found works in Signal, Tailscale and Google Home: the spare shows a **QR and a typed code and a short address**, the daily phone scans, both screens show a clear **Connected** state, and an expired code has one button, "Get a new code". The spare shows what the user will do next on the phone.

## 5. Part 3: sign-in (the daily phone)

Per subscription, in the order the user picks. First-party pairings first (Codex with ChatGPT, Claude Code with Claude, Antigravity with Google; Pi with ChatGPT is official too, AGENTS.md R3); Pi or OMP with Claude or Google, and OMP's ChatGPT route, are the informed opt-in.

1. **Before the browser** the user sees what to expect: they will leave the app, sign in if asked, approve, and come back. The form is a carousel (section 5.1).
2. **The browser** opens as a Custom Tab (the system browser tab, not an embedded WebView: Google refuses embedded WebViews, onboarding research S21), so the close button returns to our screen.
3. **While waiting** the same screen shows a countdown ("18 minutes left") and a Cancel. If the user wanders off, a notification says "Finish your Claude sign-in".
4. **Done is detected, not declared.** The device runs the harness's own `status` check and the card flips to "Signed in" by itself. No clipboard is involved for the device-code harnesses (Codex, Pi with ChatGPT). There is **no** clipboard monitoring.
5. **Paste-back harnesses (Claude Code and Antigravity: paste the code; OMP: paste the address the browser ends on; PHONE_CLIENT section 5.2)** need one thing carried back: the user copies it in the browser and gives it to our app. Codex and Pi with ChatGPT use a device code and need no paste. **Decided by the owner (22 October 2026): a "Paste" button only** ("Paste button only"). The user taps, we read the clipboard once; no automatic offer when the user returns. Android rules (documented; the Android 10 and 12 clipboard changes, cited in research reports 03 and 04 to 06, not re-read today): an app can read the clipboard **only while it is in the foreground**, it needs **no permission** and **no Play declaration**, and from Android 12 the system shows a small "pasted from your clipboard" notice. So it is not a permission issue. We never store the clipboard.
6. **Failure states**, each with one action: code expired, "Get a new code"; the host is busy, wait or Stop; 20 minutes passed, "Start again"; Antigravity has no status command, so its card says "Signed in (unverified until your first task)".

### 5.1 The guide before the browser: carousel first (decided), animation later

The owner loves accessibility and wants people to understand what is happening, without a pile of screens.

| Option | For | Against |
|---|---|---|
| A. A **carousel** of 3 or 4 annotated screenshots (swipe, with page dots) | works with a screen reader, no motion, small, one screen | static; the user must swipe |
| B. A **short animation** with a visible "Show as pictures" switch, which also follows the system's reduced-motion setting | shows the flow in a few seconds | animations need a pause control (WCAG 2.2.2); needs authoring and size |
| C. **Both**: the carousel by default, an optional short video per step | covers both | most work |

The evidence (research report 03, section D): auto-looping GIFs fail the pause rule and are large; people skip up-front tutorials and prefer short, contextual help; video should supplement text, with captions. **The owner chose A first, B later** (22 October 2026), with the sentence of instruction always in text under the pictures.

## 6. Part 4: arriving, and the health indicators

After the last sign-in the daily phone shows a **short health view**, one indicator per thing that can go wrong (the owner's list):

1. **Connection**: is the host reachable (the states of PHONE_CLIENT 3A.4: connected, reconnecting, unpaired).
2. **Sign-in per harness**: valid, or "sign in again". **A lesson from 22 October 2026: `status` is not proof.** Claude Code's `status` stayed green while the owner saw an Anthropic login expire; only a real run proves a login. So this indicator shows the result of the **last real run** ("worked 2 hours ago", or "failed: sign in again" when a run fails with an authentication error) [INFERENCE: the design, not an owner decision]. Whether it also offers an optional "Test now" (one real call, a little of the user's allowance) is open (section 8, item 7).
3. **Updates**: does the app on the host or on the phone need an update, and have the harnesses or the binaries on the host been updated for security or big new features (the host reports its harness versions; this ties to RELEASE_PLAN.md).
4. Later, possibly: is the host backed up. Not now.
5. **The host device itself** (the owner, 22 October 2026; it must not be folded into the other bars). What can go wrong on the host while setup is done:
   - **Unplugged**, or the **battery low or dead**, which means less time left. The app can read the plugged state and level (Android's standard battery broadcast); time left would be our own estimate from the level's change over time [INFERENCE]. Neither is reported to the phone yet (section 7). The view says plainly: "Host unplugged, about X hours left" or "Host battery low".
   - **Someone is using the host**: it is unlocked and another app is in front. **Whether this harms the setup is not measured.** What we know: the Pixel Tablet tests ran with the screen off; the app's foreground service keeps its sessions alive in the background (the Always on test), and a heavy foreground app competes for memory and can trigger Android's own killing [INFERENCE, not tested with our sessions]. The app cannot tell which app is in front without a special access the user must grant, so the first version can show only "screen on and unlocked" (not reported yet, section 7). A test of one session while another app is busy in front is on the list before this indicator gets wording.

Layout later ("eventually something like screen C", the photo-lab drop-off counter of the sketches, made more graphical): not part of this document.

## 7. What setup needs from the capabilities

- The host reports **plugged in**, **battery level**, **screen on and unlocked** and the **count of its processes** (new fields in `service`; today it reports only whether a lock is set, `device_secure`); everything else in part 1 is already in `service.limits`.
- A **background self-test** ("did a short job run on schedule while the screen was off?").
- The pairing and sign-in APIs of PHONE_CLIENT (the owner has not changed them).
- A per-harness **last run result** and the **versions** in the health reply.
- Harnesses without a vendor remote mode that works on our host (Codex today: its vendor mode is experimental and unproven on Android, flow-research/01) stay **one-shot in a test mode** that just forwards the reply; follow-ups go through the labs' own remote modes where they exist (owner, D28). Setup only has to say plainly what the user can and cannot do with each harness.

## 8. The owner's answers (22 October 2026) and what is still open

Decided by the owner (recorded in his words in D28):

1. **The guide before the browser:** a carousel first, the animation later (section 5.1).
2. **The clipboard:** a "Paste" button only; no offer on return (section 5, step 5).
3. **The health view:** a separate category for the state of the host device itself (section 6). What the sign-in indicator shows is not decided (item 7).

**For the next session (owner, 23 October 2026), the first thing to work on is this document's setup and first activation of the client.** Open, to research before it is built:

- **Answered by the owner, 29 October 2026 (D39): two separate apps, a client app and a host app.** Before that (PHONE_CLIENT section 9.2 Q2), with the working default of 24 October 2026, which D39 supersedes. Still open: the client app's scope, and its Play review and iOS follow-ups.
- **How the two devices find each other on the same network, how Tailscale fits (D19: the user's own Tailscale app, optional, never forced at first run), and how the app guides the user through both** (what to show, in what order, in plain words).

Not decided:

4. **Whether "while one harness runs, every other harness is sealed" stays**, and with it how many sessions may run at once. The owner's questions: can several instances of the **same** harness run (they can, with work: flow-research/07-why-one-session.md, option 1; the vault rule is not touched); one harness type as the default is "very good", maybe a later toggle for several at once with the user told they lose some protection; and what good is the vault if it cannot work with several harnesses. **The Sage's position (22 October 2026, flow-research/12), not a decision:** the vault protects the other four sign-ins from one compromised harness; it does not protect the running harness. The owner is right about the default and the later toggle. Keep the vault, one harness type at a time with several sessions of it, and rewrite the docs' overclaim "cannot read" to "cannot read by reading files". The requested Keystore probe was executed on 23 October 2026 (flow-research/13): it showed `EXPOSURE_CONFIRMED` (a same-UID child process decrypted fake sibling blobs via Android Keystore). The owner approved the off window for the experiment, but has **not** made a decision to remove the vault; whether file-read resistance and integrity baselines justify retaining it remains open for owner decision. **Owner, 23 October 2026 (D30): the vault is off by default for now, and the code is kept.** Nothing changes during setup: at first run nothing else is running.
5. Should the app ask the user to enable Developer options? Current evidence says no for one session; keep it as a later tick that appears only if the self-test fails?
6. After the Samsung test: which makers get a step-by-step card inside the app, and which a link?
7. **What the sign-in indicator in the health view shows:** the last real run per harness only (free), or also an optional "Test now" that makes one real call (a little of the user's allowance)? The owner has not decided; section 6 shows the last real run as the design's proposal.
