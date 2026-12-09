"""Adapter registry with YAML auto-loading and domain-based auto-resolution."""

from __future__ import annotations

from pathlib import Path

from land_scraper.adapters.base import BaseAdapter
from land_scraper.adapters.configurable import ConfigurableAdapter
from land_scraper.adapters.jsonld import JsonLdAdapter


class AdapterRegistry:
    """Registry managing built-in, custom Python, and YAML-configured site adapters."""

    def __init__(self, adapters_dir: str | Path | None = "adapters", auto_load: bool = True) -> None:
        self._adapters: dict[str, BaseAdapter] = {}
        self.register(JsonLdAdapter())
        if auto_load and adapters_dir is not None:
            self.load_directory(adapters_dir)

    def register(self, adapter: BaseAdapter) -> None:
        """Register an adapter instance by its lowercase name."""
        self._adapters[adapter.name.lower()] = adapter

    def get(self, name: str) -> BaseAdapter:
        """Retrieve a registered adapter by name or raise KeyError."""
        key = name.lower().strip()
        if key not in self._adapters:
            available = ", ".join(sorted(self._adapters))
            raise KeyError(f"Unknown adapter '{name}'. Available adapters: {available}")
        return self._adapters[key]

    def list_adapters(self) -> list[BaseAdapter]:
        """Return all registered adapters sorted by name."""
        return [self._adapters[k] for k in sorted(self._adapters)]

    def load_directory(self, directory: str | Path) -> list[ConfigurableAdapter]:
        """Auto-load all *.yaml and *.yml adapter recipes from a directory."""
        path = Path(directory)
        loaded: list[ConfigurableAdapter] = []
        if not path.is_dir():
            return loaded
        for yaml_file in sorted(list(path.glob("*.yaml")) + list(path.glob("*.yml"))):
            adapter = ConfigurableAdapter.from_yaml(yaml_file)
            self.register(adapter)
            loaded.append(adapter)
        return loaded

    def resolve(
        self,
        url: str,
        adapter_name: str | None = None,
        site_config: str | Path | None = None,
    ) -> BaseAdapter:
        """Resolve the best adapter for a URL.

        Priority:
        1. Explicit `site_config` YAML file
        2. Explicit `adapter_name` from registry
        3. Domain match among registered adapters
        4. Fallback universal `JsonLdAdapter`
        """
        if site_config is not None:
            return ConfigurableAdapter.from_yaml(site_config)
        if adapter_name is not None:
            return self.get(adapter_name)
        for adapter in self._adapters.values():
            if adapter.name != "jsonld" and adapter.matches_url(url):
                return adapter
        return self._adapters["jsonld"]


__all__ = [
    "AdapterRegistry",
    "BaseAdapter",
    "ConfigurableAdapter",
    "JsonLdAdapter",
]
