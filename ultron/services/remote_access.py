"""Owner identities for desktop and shared connected-account tools."""
import json
import os
import re


def is_remote_owner(channel, sender_id, conversation_id):
    identity = (str(channel), str(sender_id), str(conversation_id))
    if identity == ("dashboard", "owner", "owner"):
        return True
    if channel == "whatsapp" and str(conversation_id) == str(sender_id):
        def phone(value):
            compact = re.sub(r"[+\s().-]", "", str(value).strip())
            return compact if re.fullmatch(r"[0-9]{7,15}", compact) else ""
        sender = phone(sender_id)
        allowed = {phone(item) for item in os.getenv("WHATSAPP_ALLOWED_SENDERS", "").split(",")}
        if sender and sender in allowed:
            return True
    try:
        owners = json.loads(os.getenv("AGENT_REMOTE_OWNERS", "[]"))
    except json.JSONDecodeError:
        return False
    if not isinstance(owners, list):
        return False
    return any(isinstance(owner, dict) and identity == (
        owner.get("channel"), owner.get("sender_id"), owner.get("conversation_id"))
        for owner in owners)
