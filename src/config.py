from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from src.models import AppConfig, FeedSource, RegionConfig

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover - fallback used in minimal environments
    yaml = None

try:
    from dotenv import load_dotenv  # type: ignore
except ImportError:  # pragma: no cover - fallback used in minimal environments
    load_dotenv = None


def load_env_file(env_path: Path | None = None) -> None:
    """Load environment variables from a .env file without overriding existing vars."""
    target = env_path or Path(".env")
    if not target.exists():
        return

    if load_dotenv is not None:
        load_dotenv(dotenv_path=target, override=False)
        return

    with target.open("r", encoding="utf-8") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            if key and key not in os.environ:
                os.environ[key] = value


def _strip_yaml_comment(line: str) -> str:
    in_quote: str | None = None
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_quote == '"':
            escaped = True
            continue
        if ch in {"'", '"'}:
            if in_quote is None:
                in_quote = ch
            elif in_quote == ch:
                in_quote = None
            continue
        if ch == "#" and in_quote is None:
            return line[:idx]
    return line


def _parse_scalar(raw: str) -> Any:
    val = raw.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
        return val[1:-1]
    lower = val.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if val.isdigit() or (val.startswith("-") and val[1:].isdigit()):
        return int(val)
    return val


def _parse_inline_dict(raw: str) -> dict[str, Any]:
    inner = raw.strip()[1:-1].strip()
    result: dict[str, Any] = {}
    if not inner:
        return result

    parts: list[str] = []
    current: list[str] = []
    in_quote: str | None = None
    for ch in inner:
        if ch in {"'", '"'}:
            if in_quote is None:
                in_quote = ch
            elif in_quote == ch:
                in_quote = None
        if ch == "," and in_quote is None:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    if current:
        parts.append("".join(current))

    for part in parts:
        if ":" not in part:
            continue
        k, v = part.split(":", 1)
        result[k.strip()] = _parse_scalar(v)
    return result


def _parse_sources_yaml_fallback(text: str) -> dict[str, Any]:
    """Minimal stdlib YAML parser tailored for config/sources.yaml structure."""
    data: dict[str, Any] = {"regions": []}
    current_region: dict[str, Any] | None = None
    current_source: dict[str, Any] | None = None
    in_regions = False
    in_sources = False

    for raw_line in text.splitlines():
        cleaned = _strip_yaml_comment(raw_line).rstrip()
        if not cleaned.strip():
            continue

        indent = len(cleaned) - len(cleaned.lstrip(" "))
        stripped = cleaned.strip()

        if indent == 0:
            in_regions = False
            in_sources = False
            current_region = None
            current_source = None
            if ":" not in stripped:
                continue
            key, val = stripped.split(":", 1)
            key = key.strip()
            val = val.strip()
            if key == "regions" and not val:
                in_regions = True
                data["regions"] = []
            else:
                data[key] = _parse_scalar(val)
            continue

        if not in_regions:
            continue

        if stripped.startswith("- ") and indent <= 4:
            in_sources = False
            current_source = None
            current_region = {"sources": []}
            data["regions"].append(current_region)
            rest = stripped[2:].strip()
            if ":" in rest:
                k, v = rest.split(":", 1)
                current_region[k.strip()] = _parse_scalar(v)
            continue

        if current_region is None:
            continue

        if stripped == "sources:":
            in_sources = True
            current_source = None
            continue

        if in_sources and stripped.startswith("- "):
            rest = stripped[2:].strip()
            if rest.startswith("{") and rest.endswith("}"):
                current_source = _parse_inline_dict(rest)
                current_region["sources"].append(current_source)
            else:
                current_source = {}
                current_region["sources"].append(current_source)
                if ":" in rest:
                    k, v = rest.split(":", 1)
                    current_source[k.strip()] = _parse_scalar(v)
            continue

        if in_sources and current_source is not None and indent >= 8 and ":" in stripped:
            k, v = stripped.split(":", 1)
            current_source[k.strip()] = _parse_scalar(v)
            continue

        if ":" in stripped:
            in_sources = False
            k, v = stripped.split(":", 1)
            v_str = v.strip()
            if k.strip() == "sources" and not v_str:
                in_sources = True
            else:
                current_region[k.strip()] = _parse_scalar(v_str)

    return data


def load_config(path: str | Path) -> AppConfig:
    """Load and validate application configuration from YAML."""
    config_path = Path(path)
    if not config_path.exists():
        raise FileNotFoundError(f"Configuration file not found: {config_path}")

    raw_text = config_path.read_text(encoding="utf-8")
    if yaml is not None:
        raw_data = yaml.safe_load(raw_text)
    else:
        raw_data = _parse_sources_yaml_fallback(raw_text)

    if not isinstance(raw_data, dict):
        raise ValueError("Configuration root must be a YAML mapping")

    raw_regions = raw_data.get("regions")
    if not isinstance(raw_regions, list) or not raw_regions:
        raise ValueError("Configuration must define a non-empty 'regions' list")

    regions: list[RegionConfig] = []
    for region_entry in raw_regions:
        if not isinstance(region_entry, dict):
            raise ValueError("Each region entry must be a mapping")
        region_id = str(region_entry.get("id", "")).strip()
        region_name = str(region_entry.get("name", "")).strip()
        raw_sources = region_entry.get("sources")
        if not region_id or not region_name:
            raise ValueError("Each region must define non-empty 'id' and 'name'")
        if not isinstance(raw_sources, list) or not raw_sources:
            raise ValueError(f"Region '{region_id}' must define at least one source")

        sources: list[FeedSource] = []
        for src in raw_sources:
            if not isinstance(src, dict):
                raise ValueError(f"Invalid source entry in region '{region_id}'")
            src_name = str(src.get("name", "")).strip()
            src_url = str(src.get("url", "")).strip()
            if not src_name:
                raise ValueError(f"Source in region '{region_id}' is missing 'name'")
            if not (src_url.startswith("http://") or src_url.startswith("https://")):
                raise ValueError(
                    f"Source '{src_name}' in region '{region_id}' has invalid URL: {src_url}"
                )
            sources.append(FeedSource(name=src_name, url=src_url))

        regions.append(RegionConfig(id=region_id, name=region_name, sources=sources))

    return AppConfig(
        max_age_hours=int(raw_data.get("max_age_hours", 28)),
        max_items_per_feed=int(raw_data.get("max_items_per_feed", 10)),
        max_items_per_region=int(raw_data.get("max_items_per_region", 18)),
        language=str(raw_data.get("language", "uk")),
        regions=regions,
    )
