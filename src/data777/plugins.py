"""External & Built-in Operators / Panels Registry (FiftyOne-style extensibility)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import requests
import yaml


class PluginRegistry:
    def __init__(self, config_path: str | Path = "plugins.yaml"):
        self.config_path = Path(config_path)
        self._plugins: dict[str, dict[str, Any]] = {}
        self.reload()

    def reload(self) -> list[dict[str, Any]]:
        self._plugins.clear()
        if not self.config_path.exists():
            return []
        raw = yaml.safe_load(self.config_path.read_text(encoding="utf-8")) or {}
        for item in raw.get("plugins", []):
            name = item.get("name")
            url = (item.get("url") or "").rstrip("/")
            if not name or not url:
                continue
            manifest: dict[str, Any] = {"name": name, "url": url, "operators": [], "panels": [], "healthy": False}
            try:
                resp = requests.get(f"{url}/manifest", timeout=3.0)
                if resp.ok:
                    data = resp.json()
                    manifest.update(data)
                    manifest["url"] = url
                    manifest["healthy"] = True
            except Exception:
                pass
            self._plugins[name] = manifest
        return self.list_plugins()

    def list_plugins(self) -> list[dict[str, Any]]:
        return list(self._plugins.values())

    def get(self, name: str) -> dict[str, Any] | None:
        return self._plugins.get(name)

    def invoke_operator(self, plugin_name: str, operator_name: str, payload: dict[str, Any]) -> Any:
        plugin = self._plugins.get(plugin_name)
        if not plugin:
            raise KeyError(f"plugin {plugin_name!r} not found")
        resp = requests.post(
            f"{plugin['url']}/operators/{operator_name}",
            json=payload,
            timeout=300.0,
        )
        resp.raise_for_status()
        return resp.json() if resp.content else None
