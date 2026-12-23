import json
import threading
import time
import urllib.request

from runtime.resource_manager import resource_scheduler


HIGH_MODEL = "qwen2.5:7b-instruct-q4_K_M"
LIGHT_MODEL = "qwen2.5:3b"
OLLAMA_URL = "http://localhost:11434"


class ModelManager:
    def __init__(self):
        self._lock = threading.RLock()
        self._inference_lock = threading.Lock()
        self.active_model = None
        self.last_status = ""
        self.last_switch_error = ""
        self.switching = False

    def begin_inference(self, cancelled=lambda: False):
        while not cancelled():
            if self._inference_lock.acquire(timeout=0.1):
                return True, ""
        return False, "Inference cancelled while waiting for the active local model task."

    def end_inference(self):
        if self._inference_lock.locked():
            self._inference_lock.release()

    def available_models(self):
        try:
            with urllib.request.urlopen(OLLAMA_URL + "/api/tags", timeout=5) as response:
                data = json.loads(response.read().decode("utf-8"))
            return {
                str(item.get("name", ""))
                for item in data.get("models", [])
                if isinstance(item, dict)
            }
        except Exception as error:
            self.last_status = "Could not verify Ollama models: " + str(error)
            return set()

    def resident_models(self):
        try:
            with urllib.request.urlopen(OLLAMA_URL + "/api/ps", timeout=5) as response:
                data = json.loads(response.read().decode("utf-8"))
            return {
                str(item.get("name", ""))
                for item in data.get("models", [])
                if isinstance(item, dict)
            }
        except Exception:
            return set()

    def unload_model(self, model, cancelled=lambda: False):
        if cancelled():
            return False, "Model unload cancelled before it started."
        try:
            body = json.dumps({
                "model": model,
                "prompt": "",
                "keep_alive": 0,
            }).encode("utf-8")
            request = urllib.request.Request(
                OLLAMA_URL + "/api/generate",
                data=body,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=5):
                pass
        except Exception as error:
            return False, "Could not unload " + model + ": " + str(error)

        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if cancelled():
                return False, "Model switching cancelled while waiting for the previous model to unload."
            if model not in self.resident_models():
                return True, ""
            time.sleep(0.25)
        return False, "The previous Ollama model did not unload within 8 seconds."

    def prepare_model(self, requested_model, cancelled=lambda: False, max_attempts=3):
        requested_model = requested_model or HIGH_MODEL
        if requested_model not in {HIGH_MODEL, LIGHT_MODEL}:
            return False, "Unknown requested Ollama model: " + requested_model

        with self._lock:
            if cancelled():
                return False, "Model switching cancelled."

            available = self.available_models()
            if requested_model not in available:
                if requested_model == LIGHT_MODEL:
                    return False, (
                        "Qwen 2.5 3B is not installed. Run "
                        "'ollama pull qwen2.5:3b', then retry. ULTRON can continue with 7B."
                    )
                return False, (
                    "Qwen 2.5 7B is not installed. Run "
                    "'ollama pull qwen2.5:7b-instruct-q4_K_M', then retry."
                )

            resident = self.resident_models()
            resident_approved = resident & {HIGH_MODEL, LIGHT_MODEL}
            if requested_model in resident_approved and len(resident_approved) == 1:
                self.active_model = requested_model
                self.last_status = "Using " + requested_model
                self.last_switch_error = ""
                return True, ""

            for attempt in range(1, max_attempts + 1):
                if cancelled():
                    return False, "Model switching cancelled."

                resident = self.resident_models()
                for model in resident & {HIGH_MODEL, LIGHT_MODEL}:
                    if model != requested_model:
                        ok, error = self.unload_model(model, cancelled=cancelled)
                        if not ok:
                            self.last_switch_error = error
                            return False, error

                resident = self.resident_models()
                other_models = resident & {HIGH_MODEL, LIGHT_MODEL} - {requested_model}
                if other_models:
                    if attempt < max_attempts:
                        time.sleep(0.5)
                        continue
                    return False, "Could not ensure that only the requested Ollama model is resident."

                snapshot = resource_scheduler.snapshot()
                if snapshot.available_mb < 900.0 or snapshot.commit_percent >= 92.0:
                    if attempt < max_attempts:
                        time.sleep(0.75)
                        continue
                    return False, (
                        "Memory is too low to start " + requested_model +
                        " safely. Available RAM: " + str(snapshot.available_mb) +
                        " MB; commit: " + str(snapshot.commit_percent) + "%."
                    )

                self.active_model = requested_model
                self.switching = False
                self.last_status = "Using " + requested_model
                self.last_switch_error = ""
                return True, ""

        return False, "Model switching failed after bounded retries."


model_manager = ModelManager()
