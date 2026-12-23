import requests
import sounddevice as sd

from browser.engine import browser_status
from vision.ocr import ocr_status


OLLAMA_URL = "http://localhost:11434"
DEFAULT_MODEL = "qwen2.5:7b-instruct-q4_K_M"


def check_ollama(model=DEFAULT_MODEL):
    try:
        response = requests.get(OLLAMA_URL + "/api/tags", timeout=3)
        response.raise_for_status()
        models = {
            str(item.get("name", ""))
            for item in response.json().get("models", [])
            if isinstance(item, dict)
        }
        if model not in models:
            return False, (
                f"Ollama is running, but model '{model}' is missing. "
                f"Run: ollama pull {model}"
            )
        return True, f"Ollama is running and model '{model}' is available."
    except Exception as error:
        return False, (
            "Ollama is unavailable. Install/start Ollama, then run: "
            f"ollama pull {model}. Connection detail: {error}"
        )


def check_microphone():
    try:
        sd.check_input_settings(samplerate=16000, channels=1, dtype="float32")
        return True, "A usable microphone input is available."
    except Exception as error:
        return False, f"No usable microphone was detected: {error}"


def check_optional_dependencies():
    return {
        "browser": browser_status(),
        "ocr": ocr_status(),
    }
