from dataclasses import dataclass
from typing import Dict, Iterable, List, Tuple


@dataclass(frozen=True)
class ToolCapability:
    name: str
    description: str
    purpose: str
    input_schema: Dict
    required_permissions: Tuple[str, ...]
    expected_output: str
    risk: str
    dependencies: Tuple[str, ...] = ()


class CapabilityToolRegistry:
    def __init__(self):
        self._tools: Dict[str, ToolCapability] = {}

    def register(self, tool: ToolCapability) -> None:
        if not tool.name or tool.name in self._tools:
            raise ValueError("Tool names must be unique and non-empty.")
        self._tools[tool.name] = tool

    def get(self, name: str):
        return self._tools.get(name)

    def names(self) -> List[str]:
        return sorted(self._tools)

    def validate_name(self, name: str) -> bool:
        return name in self._tools

    def prompt_metadata(self, names=None) -> str:
        lines = []
        selected = names or self.names()
        for name in selected:
            tool = self._tools.get(name)
            if not tool:
                continue
            required = ", ".join(tool.required_permissions) or "none"
            lines.append(
                f"- {name}: {tool.description} "
                f"Purpose={tool.purpose}; permissions={required}; "
                f"risk={tool.risk}; output={tool.expected_output}"
            )
        return "\n".join(lines)


def build_capability_registry(tool_schemas: Iterable[Dict]) -> CapabilityToolRegistry:
    registry = CapabilityToolRegistry()
    elevated = {
        "delete_file", "close_window", "lock_pc", "power_action", "run_command",
        "kill_process", "edit_file", "create_file", "move_file", "rename_file",
    }
    medium = {
        "open_app", "open_website", "search_web", "create_folder", "type_text",
        "press_keys", "scroll", "take_screenshot", "click_element", "set_volume",
        "set_brightness", "media_control", "window_action", "focus_window",
        "mouse_action", "active_window", "read_visible_text", "screen_ocr", "browser_action",
    }
    for tool in tool_schemas:
        function = tool.get("function", {})
        name = function.get("name")
        if not name:
            continue
        description = function.get("description", "")
        parameters = function.get("parameters", {})
        if name in elevated:
            risk = "high" if name in {"run_command", "power_action", "delete_file", "kill_process"} else "medium"
        elif name in medium:
            risk = "medium"
        else:
            risk = "low"

        if name in {"delete_file", "power_action", "lock_pc", "close_window", "kill_process", "run_command"}:
            permissions = ("confirmation", "desktop.control")
        elif name in {"create_file", "edit_file", "move_file", "copy_file", "rename_file", "create_folder"}:
            permissions = ("filesystem.write",)
        elif name in {"read_file", "list_folder", "search_files", "open_path"}:
            permissions = ("filesystem.read",)
        elif name in {"open_app", "open_website", "search_web", "type_text", "press_keys", "scroll",
                      "take_screenshot", "focus_window", "window_action", "click_element", "list_controls",
                      "list_windows", "set_volume", "set_brightness", "media_control", "open_settings",
                      "mouse_action", "active_window", "read_visible_text", "screen_ocr", "browser_action"}:
            permissions = ("desktop.control",)
        elif name in {"clipboard_get", "clipboard_set"}:
            permissions = ("clipboard.read",) if name == "clipboard_get" else ("clipboard.write",)
        else:
            permissions = ("local.read",)

        purpose = description.split(".")[0].strip() or "Execute the named operation."
        expected_output = "A verified success or failure result with a human-readable explanation."
        dependencies = ()
        if name in {"edit_file", "open_path", "move_file", "copy_file", "rename_file", "delete_file"}:
            dependencies = ("filesystem.location",)
        elif name in {"type_text", "press_keys", "scroll", "click_element", "window_action", "close_window"}:
            dependencies = ("active_window",)

        registry.register(ToolCapability(
            name=name,
            description=description,
            purpose=purpose,
            input_schema=parameters,
            required_permissions=permissions,
            expected_output=expected_output,
            risk=risk,
            dependencies=dependencies,
        ))
    return registry

