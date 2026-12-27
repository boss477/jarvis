import time
from ultron.services.overlay import UltronOverlay, OverlayState

def test_companion():
    print("Launching Clicky Desktop Companion test...")
    overlay = UltronOverlay(x=100, y=100)
    overlay.start()
    time.sleep(1.5)

    states = [
        (OverlayState.LISTENING, "Listening to boss..."),
        (OverlayState.THINKING, "Searching web..."),
        (OverlayState.WORKING, "Running batch script..."),
        (OverlayState.SPEAKING, "Done! Found the results."),
        (OverlayState.IDLE, "Idle"),
    ]

    for state, text in states:
        print(f"Testing state: {state.name} with text: {text}")
        overlay.set_state(state)
        overlay.set_text(text, ttl=3.0)
        time.sleep(3.0)

    print("Companion test completed successfully.")

if __name__ == "__main__":
    test_companion()