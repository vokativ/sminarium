"""The "asks" classifier of agentd's ACP broker (docs/ACP.md section 8A): is the agent's last message of a finished turn waiting for the user?

Two tiers, purely local string logic over the broker's merged, redacted last-message text. No model is ever called and no text leaves this
module: the result is the tier plus the NAMES of the rules that fired, never a phrase or a character of the message.

    prepare: strip fenced code, inline code and URLs
    tier 1 QUESTION: a '?' in the last 600 characters, or a class A phrase in the last 250
    tier 2 MAYBE:    not tier 1, and a class B phrase in the last 250

The phrase families and the two windows are those of private-artifacts/question-heuristics/recommendation-v2.md (section 3), taken from its
feature extractor and frozen: class B is the hand-off grammar (decision_for_you, waiting_user, if_you, your_call), class A is every other
family. The app runs the same rules in lab/android-auth-lab/src/AcpAsks.java; lab/client/tests/acp_asks_cases.json is run through both.
"""
import re

QUESTION = "question"
MAYBE = "maybe"
QUESTION_MARK_WINDOW = 600
PHRASE_WINDOW = 250
MAX_TEXT = 262144  # the newest characters of a message kept while it streams (bounds memory)
QMARK = "qmark"  # the rule name of the question-mark signal

_FENCE = re.compile(r"```.*?```", re.S)
_INLINE = re.compile(r"`[^`\n]*`")
_URL = re.compile(r"https?://\S+")

# Class A, the phrases aimed at the user: a request, a question, a choice. Dict order is the order names are reported in.
_CLASS_A = {
    "should_i": r"\b(should|shall) (i|we)\b",
    "would_you": r"\bwould you (like|prefer|want)\b",
    "do_you_want": r"\bdo you (want|prefer|need|have|know)\b",
    "want_me": r"\bwant me to\b",
    "let_me_know": r"\blet me know\b",
    "which": r"\bwhich (one|option|do you|would you|of (these|them))\b",
    "tell_me": r"\btell me\b",
    "please_x": r"\bplease (confirm|choose|specify|clarify|advise|provide|decide|say|reply|answer|share|let me)\b",
    "say_reply": r"\b(say|reply|answer|respond|write back) (with |like |by |in one line|which|if you|when|the word|[\"“'`])",
    "can_could_you": r"\b(can|could|would|will) you (please )?(confirm|provide|share|tell|send|clarify|check|give|paste|point|say|let)\b",
    "before_i": r"\bbefore i (proceed|continue|go|start|do|make|change|run|apply|implement|move)\b",
    "once_you": r"\bonce you (confirm|tell|let|approve|answer|reply|say|decide|have|provide)\b",
    "i_need": r"\bi need (you|your|to know|a decision|an answer|input|confirmation)\b",
    "proceed_q": r"\b(ok|okay) to (proceed|go|continue)\b|\bproceed\?|\bgo ahead\?|\bshall we\b",
    "reply_with": r"\b(reply|respond|answer) (with|yes|no)\b|\bsay the word\b|\bgive me the go\b|\bsay (yes|go|ok)\b",
    "how_would": r"\bhow (would|do) you (like|want|prefer)\b|\bwhat would you (like|prefer)\b",
    "options": r"\b(option|choice) ?[ab1-3]\b|\boptions?:[ \t]*$",
    "sr": r"\b(da li|želiš|zelis|želite|javi|reci mi|šta misliš|sta mislis|hoćeš|hoces|da nastavim|sačekam|sacekam|kako želiš|koju)\b",
}
# Class B, the hand-off grammar: "when you're ready", "once you've", "for you:", "waiting for you", "if you want", "your call".
_CLASS_B = {
    "waiting_user": r"\b(waiting|awaiting|waits?|standing by) (on |for )?(you|your|the owner|owner)\b|\bwaiting for (a|your) (go|decision|answer|reply|approval)\b",
    "decision_for_you": (r"\b(decisions?|questions?|needs?|input|approval|go-ahead) (for|from) you\b|\bfor you:|\bneeds you\b"
                         r"|\byour (decision|go|go-ahead|approval|pick|choice)\b|\bwhen you['’]?re ready\b|\btell me when\b|\bsay when\b|\bonce you['’]?ve\b"),
    "your_call": r"\b(your call|your decision|up to you|you decide|your choice)\b",
    "if_you": r"\bif you (want|like|prefer|['’]d like|would like|agree|approve|confirm|are ok|['’]re ok)\b",
}
CLASS_A = {name: re.compile(pattern, re.I | re.M) for name, pattern in _CLASS_A.items()}
CLASS_B = {name: re.compile(pattern, re.I | re.M) for name, pattern in _CLASS_B.items()}


def clean(text):
    """Fenced code, inline code and URLs become a space, so a question in a code block or a "?" in a link is not read as the agent's."""
    return _URL.sub(" ", _INLINE.sub(" ", _FENCE.sub(" ", text)))


def tier(signals):
    """The tier the named rules give: tier 1 for the question mark or any class A family, else tier 2 for a class B family, else None."""
    names = set(signals)
    if QMARK in names or names & CLASS_A.keys():
        return QUESTION
    return MAYBE if names & CLASS_B.keys() else None


def classify(text):
    """(tier or None, [names of every rule that fired]) for a text. Content-free."""
    if not isinstance(text, str):
        return None, []
    prepared = clean(text).strip()
    signals = []
    if "?" in prepared[-QUESTION_MARK_WINDOW:]:
        signals.append(QMARK)
    tail = prepared[-PHRASE_WINDOW:]
    signals += [name for name, pattern in CLASS_A.items() if pattern.search(tail)]
    signals += [name for name, pattern in CLASS_B.items() if pattern.search(tail)]
    return tier(signals), signals


class TurnText:
    """The text of the agent's last message while a turn runs: what comes after the newest tool call (a new tool call, or the echo of the user's
    own message, starts it over). Thought chunks and every other update change nothing. Bounded by MAX_TEXT. Called under the broker's lock."""

    def __init__(self):
        self.text = ""

    def note(self, update):
        """An update of the turn (the `update` object of a session/update)."""
        kind = update.get("sessionUpdate") if isinstance(update, dict) else None
        if kind == "agent_message_chunk":
            content = update.get("content")
            chunk = content.get("text") if isinstance(content, dict) and content.get("type") == "text" else None
            if isinstance(chunk, str) and chunk:
                self.text = (self.text + chunk)[-MAX_TEXT:]
        elif kind in ("tool_call", "user_message_chunk"):
            self.text = ""

    def take(self):
        """The text so far, and starts over."""
        text, self.text = self.text, ""
        return text

    def reset(self):
        self.text = ""
