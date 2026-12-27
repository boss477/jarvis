import http.client
import threading
from urllib.parse import urlencode

from ultron.services.call_agent import CallAgent, normalize_number, owner_target, spoken_digits
from ultron.services.voice_webhook import VoiceSessionStore, create_voice_webhook_server


def agent(tmp_path, **kw):
    said = []
    store = VoiceSessionStore(tmp_path / "sessions.json")
    calls = CallAgent(sessions=store, owner_numbers=["+91 98765 43210"], pin=kw.pop("pin", "2468"),
                      notify=said.append,
                      owner_context=lambda: "Ultron task briefing: 1 active task. Inbox: 2 need you.",
                      create_task=lambda text, caller: f"Task created: {text}",
                      llm=lambda system, turns, text: ("Thanks, I'll pass that on. Goodbye.", True)
                      if "number" in text else ("Got it. What's it about?", False), **kw)
    return calls, store, said


def test_helpers(monkeypatch):
    assert spoken_digits("two four six eight") == "2468"
    assert spoken_digits("my pin is 2 4 6 8") == "2468"
    assert normalize_number("+91 98765-43210") == "+919876543210" and normalize_number("12345") == ""
    monkeypatch.setenv("OWNER_NOTIFY", "whatsapp:+919876543210")
    assert owner_target() == ("whatsapp", "+919876543210")


def test_owner_needs_pin_then_gets_briefing_and_tasks(tmp_path):
    calls, store, said = agent(tmp_path)
    reply, end, sid = calls.new_call({"From": "+919876543210"})
    assert "PIN" in reply and not end
    assert calls.respond(sid, "one two three four") == ("That didn't match. Please say your PIN again.", False)
    assert calls.respond(sid, "two four six eight")[0] == "Got it. What do you need?"
    assert "2 need you" in calls.respond(sid, "what's new")[0]
    assert calls.respond(sid, "add a task to book the dentist")[0] == "Task created: book the dentist"
    assert calls.respond(sid, "that's all, bye") == ("Bye, boss.", True)
    calls.call_ended(sid)
    assert said == []   # your own call isn't reported back to you


def test_wrong_pins_end_call_and_alert(tmp_path):
    calls, store, said = agent(tmp_path)
    _, _, sid = calls.new_call({"From": "+919876543210"})
    for _ in range(2):
        assert not calls.respond(sid, "1111")[1]
    assert calls.respond(sid, "1111") == ("That didn't match. Goodbye.", True)
    assert said and "Three wrong PINs" in said[0]


def test_no_pin_configured_means_owner_number_is_screened(tmp_path):
    calls, _, _ = agent(tmp_path, pin="")
    reply, _, _ = calls.new_call({"From": "+919876543210"})
    assert "AI assistant" in reply


def test_unknown_caller_is_screened_and_summarized(tmp_path):
    calls, store, said = agent(tmp_path)
    reply, end, sid = calls.new_call({"From": "+14155550123"})
    assert "AI assistant" in reply and store.get(sid)["meta"]["mode"] == "screen"
    assert calls.respond(sid, "This is Ravi from the courier about a delivery") == ("Got it. What's it about?", False)
    assert calls.respond(sid, "my number is 98400 11111")[1] is True
    calls.call_ended(sid)
    calls.call_ended(sid)  # status callback after hang-up must not report twice
    assert len(said) == 1 and said[0].startswith("Missed-call message from +14155550123")
    assert "Ravi from the courier" in said[0]


def test_outbound_calls_keep_existing_reply_and_get_summary(tmp_path):
    calls, store, said = agent(tmp_path, outbound_reply=lambda opener, turns, text: ("Noted, thanks.", False))
    sid = store.create("Hi, I'm an AI assistant calling to confirm Friday's booking.")
    assert calls.respond(sid, "Yes Friday at 6 works") == ("Noted, thanks.", False)
    calls.call_ended(sid)
    assert said[0].startswith("Call summary from the person you called: Yes Friday at 6 works")


def test_webhook_routes_new_calls_with_a_session(tmp_path, monkeypatch):
    monkeypatch.delenv("PUBLIC_VOICE_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("TWILIO_AUTH_TOKEN", raising=False)
    calls, store, said = agent(tmp_path)
    import ultron.services.voice_webhook as vw
    monkeypatch.setattr(vw, "VOICE_SESSIONS", store)
    server = create_voice_webhook_server(calls.respond, new_call=calls.new_call, call_ended=calls.call_ended)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        host, port = server.server_address

        def post(path, form):
            conn = http.client.HTTPConnection(host, port)
            conn.request("POST", path, urlencode(form), {"Content-Type": "application/x-www-form-urlencoded"})
            response = conn.getresponse()
            return response.status, response.read().decode()

        status, body = post("/voice/respond", {"From": "+14155550123"})
        assert status == 200 and "AI assistant" in body and "session=" in body
        sid = body.split("session=")[1].split('"')[0]
        status, body = post(f"/voice/respond?session={sid}", {"SpeechResult": "my number is 123"})
        assert "<Hangup/>" in body and said and said[0].startswith("Missed-call message")
    finally:
        server.shutdown()
        server.server_close()
