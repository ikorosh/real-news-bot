import os
from pathlib import Path

import yaml


def load_config(path: str = "config.yaml") -> dict:
    """Load config.yaml and inject secrets from environment variables."""
    config_path = Path(path)
    if not config_path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    with open(config_path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    if not isinstance(config, dict):
        raise ValueError("config.yaml must contain a YAML mapping at the top level.")

    config["telegram_bot_token"] = os.getenv("TELEGRAM_BOT_TOKEN", "")
    config["telegram_channel_id"] = os.getenv("TELEGRAM_CHANNEL_ID", "")
    config["gemini_api_key"] = os.getenv("GEMINI_API_KEY", "")
    config["dry_run"] = os.getenv("DRY_RUN", "0").lower() in ("1", "true", "yes")

    return config


def validate_secrets(config: dict) -> None:
    """Fail fast with a clear message when required secrets are missing."""
    if not config.get("gemini_api_key"):
        raise SystemExit(
            "Missing GEMINI_API_KEY. Add it as a GitHub secret or set it in PowerShell before running."
        )

    if not config.get("dry_run"):
        if not config.get("telegram_bot_token"):
            raise SystemExit(
                "Missing TELEGRAM_BOT_TOKEN. Add it as a GitHub secret or set it in PowerShell."
            )
        if not config.get("telegram_channel_id"):
            raise SystemExit(
                "Missing TELEGRAM_CHANNEL_ID. Add it as a GitHub secret or set it in PowerShell."
            )


def get_path(config: dict, keys: list, default=None):
    """Safely read a nested config value with a default."""
    node = config
    for key in keys:
        if not isinstance(node, dict) or key not in node:
            return default
        node = node[key]
    return node if node is not None else default
