"""Spoken Action Security Gate.

Prevents indirect prompt injection from screen contents or web pages.
Act tags ([CLICK], [TYPE], [HOTKEY]) are ONLY permitted if the user's spoken
audio turn contained an explicit action intent (command / action verb).
Purely informational questions ("what is this error", "where is the button")
will drop act tags to protect against malicious screen prompts.
Guide tags ([POINT]) are read-only and always permitted.
"""

import re
from loguru import logger

# Question starters that indicate pure query unless followed by an imperative
_PURE_QUESTION_PREFIXES = (
    "what is",
    "what does",
    "what are",
    "what's",
    "whats",
    "where is",
    "where's",
    "why is",
    "why did",
    "why does",
    "how does",
    "how do i",
    "how can i",
    "explain",
    "describe",
    "can you read",
    "what is on",
    "tell me about",
)

# Action verbs indicating the user commanded an action
_ACTION_VERBS = re.compile(
    r"\b("
    r"open|launch|start|run|execute|"
    r"click|press|hit|tap|select|choose|"
    r"type|write|enter|fill|put|input|"
    r"close|quit|kill|stop|terminate|exit|"
    r"lock|sleep|restart|shutdown|"
    r"mute|unmute|pause|resume|play|"
    r"set|change|adjust|turn|switch|focus|"
    r"minimize|maximize|restore|resize|"
    r"search|find|google"
    r")\b",
    re.IGNORECASE,
)

# Tags categorized by mode
GUIDE_TAGS = {"POINT", "WAIT"}
ACT_TAGS = {"CLICK", "TYPE", "HOTKEY", "OPEN"}


class ActionGate:
    """Evaluates whether an execution tag is authorized by spoken user intent."""

    def __init__(self):
        self._last_user_text: str = ""

    def update_user_utterance(self, text: str) -> None:
        """Record the user's latest spoken transcription."""
        if text and text.strip():
            self._last_user_text = text.strip()

    @property
    def last_user_utterance(self) -> str:
        return self._last_user_text

    def has_action_intent(self, text: str | None = None) -> bool:
        """Check if the given (or latest) user text contains action intent."""
        u_text = (text if text is not None else self._last_user_text).strip().lower()
        if not u_text:
            return False

        # If it starts with a question prefix, require an action command verb
        # that is not just an object in the question (e.g. "where is the save button" -> question)
        is_question = u_text.startswith(_PURE_QUESTION_PREFIXES) or u_text.endswith("?")

        # Check for action commands
        has_verbs = bool(_ACTION_VERBS.search(u_text))

        if is_question:
            # Questions like "where is X", "what is X" are guide questions, not act commands
            # unless compound command: "where is chrome and open it"
            if any(conj in u_text for conj in [" and open", " and click", " and type", " and run", " please open", " please click"]):
                return True
            return False

        return has_verbs

    def is_tag_allowed(self, tag_name: str, user_text: str | None = None) -> tuple[bool, str]:
        """Determine if a tag is allowed to fire based on user voice intent."""
        tag = tag_name.upper().strip()

        # Guide tags are always allowed
        if tag in GUIDE_TAGS:
            return True, "Guide tag allowed"

        # Act tags require spoken action intent
        target_text = user_text if user_text is not None else self._last_user_text
        if self.has_action_intent(target_text):
            return True, f"Act tag '{tag}' authorized by user intent: '{target_text}'"

        reason = (
            f"Security Gate BLOCKED [{tag}]: user prompt '{target_text}' "
            "did not contain spoken action intent (possible prompt injection from screen/untrusted text)"
        )
        logger.warning(f"[action_gate] {reason}")
        return False, reason


# Global singleton instance
action_gate = ActionGate()
