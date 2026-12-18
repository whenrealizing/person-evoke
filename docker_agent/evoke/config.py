from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Tuple

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

RPK_APP_ID = "com.personevoke.band"


def _resolve_static_dir() -> Path:
    for candidate in (
        Path(__file__).resolve().parent.parent / "static",
        Path.cwd() / "static",
        Path("/app/static"),
    ):
        if candidate.is_dir():
            return candidate
    return Path.cwd() / "static"


STATIC_DIR = _resolve_static_dir()

MODE_ALIASES: Dict[str, str] = {
    "once": "once",
    "单次": "once",
    "一次": "once",
    "仅一次": "once",
    "everyday": "everyday",
    "daily": "everyday",
    "每天": "everyday",
    "每日": "everyday",
    "workday": "workday",
    "工作日": "workday",
    "holiday": "holiday",
    "节假日": "holiday",
    "mon_to_fri": "mon_to_fri",
    "周一至周五": "mon_to_fri",
    "周一到周五": "mon_to_fri",
    "weekend": "weekend",
    "周末": "weekend",
    "weekly": "weekly",
    "每周": "weekly",
    "monthly": "monthly",
    "每月": "monthly",
    "yearly": "yearly",
    "每年": "yearly",
    "custom": "custom",
}

DEFAULT_STUDY_APPS = "Books,微信读书,Obsidian,Notion,GoodNotes,Notability,Preview,Anki,Kindle,MarginNote"
LEGACY_STUDY_APPS = DEFAULT_STUDY_APPS + ",ChatGPT,Claude,Gemini,Perplexity"

DEFAULT_MONITOR_CONFIG: Dict[str, Any] = {
    "monitor_enabled": True,
    "monitor_interval_min": 15,
    "battery_low_threshold": 20,
    "hr_high_threshold": 120,
    "hr_low_threshold": 45,
    "sedentary_alert_min": 60,
    "active_hours_start": "08:30",
    "active_hours_end": "22:30",
    "study_supervision_enabled": True,
    "alert_cooldown_min": 15,
    "mac_monitor_enabled": True,
    "mac_idle_threshold_sec": 180,
    "focus_whitelist": "Code,Cursor,Antigravity,Terminal,iTerm2,Obsidian,Notion,Preview,Xcode,PyCharm,Books",
    "distraction_blacklist": "Steam,WeChat,微信,Douyin,抖音,Bilibili,Weibo,微博,Discord,QQ,Telegram,X,Twitter,Tweetie2,小红书,Xiaohongshu,YouTube,知乎,Zhihu,Reddit,TikTok",
    "focus_url_whitelist": "github.com,arxiv.org,stackoverflow.com,docs.,leetcode,notion.so,localhost,127.0.0.1,scholar.google",
    "distraction_url_blacklist": "bilibili.com,youtube.com,douyin.com,xiaohongshu.com,weibo.com,zhihu.com,reddit.com,twitch.tv,tiktok.com,x.com,twitter.com",
    "distraction_grace_sec": 30,
    "music_hud_enabled": True,
    "weather_city": "Beijing",
    "weather_lat": 39.9042,
    "weather_lon": 116.4074,
    "weather_auto_sync": True,
    "active_scene": "daily",
    "core_focus_target_min": 60,
    "bedtime_target": "23:30",
    "inactivity_nudge_min": 25,
    "overwork_alert_min": 90,
    "public_release_gap_days": 5,
    "auto_free_mode_enabled": True,
    "study_app_keywords": DEFAULT_STUDY_APPS,
    "study_url_keywords": "arxiv.org,docs.,scholar.google,wikipedia.org,coursera,udemy,developer.mozilla,medium.com,substack.com,leetcode,stackoverflow.com",
    "build_app_keywords": "Code,Cursor,Antigravity,Xcode,PyCharm,Terminal,iTerm2,Figma,Sketch,Pages,Keynote,Blender",
    "build_url_keywords": "github.com,gitlab.com,localhost,127.0.0.1,vercel.com,figma.com,linear.app",
}


class Settings(BaseSettings):
    """Typed runtime configuration loaded from environment variables and optional .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    band_uuid: str = Field(default="", validation_alias="BAND_UUID")
    band_auth_key: str = Field(default="", validation_alias="BAND_AUTH_KEY")
    band_companion_type: int = Field(default=1, validation_alias="BAND_COMPANION_TYPE")

    bridge_host: str = Field(default="host.docker.internal", validation_alias="BRIDGE_HOST")
    bridge_port: int = Field(default=18923, validation_alias="BRIDGE_PORT")
    bridge_token: str = Field(default="", validation_alias="BRIDGE_TOKEN")

    evoke_web_url: str = Field(default="http://host.docker.internal:18765", validation_alias="EVOKE_WEB_URL")
    evoke_db_path: str = Field(default="/app/data/evoke.db", validation_alias="EVOKE_DB_PATH")
    project_dir: str = Field(default="/path/to/person-evoke", validation_alias="PROJECT_DIR")

    llm_api_key: str = Field(default="", validation_alias="LLM_API_KEY")
    llm_base_url: str = Field(default="https://api.openai.com/v1", validation_alias="LLM_BASE_URL")
    llm_model: str = Field(default="gpt-4o-mini", validation_alias="LLM_MODEL")

    @property
    def db_path(self) -> Path:
        return Path(self.evoke_db_path)

    @property
    def rpk_default_path(self) -> Path:
        return self.db_path.parent / "rpk" / "person-evoke-band.rpk"


@lru_cache(maxsize=1)
def _cached_settings() -> Settings:
    return Settings()


def get_settings(reload: bool = False) -> Settings:
    """Return runtime Settings; pass reload=True when env vars change (e.g., tests)."""
    if reload:
        _cached_settings.cache_clear()
    return _cached_settings()


def reset_settings_cache() -> None:
    _cached_settings.cache_clear()


class BandConfigError(RuntimeError):
    """Raised when BAND_UUID or BAND_AUTH_KEY is missing."""


def require_band_creds(uuid_override: str | None = None, key_override: str | None = None) -> Tuple[str, str]:
    settings = get_settings()
    uuid = (uuid_override or settings.band_uuid).strip()
    key = (key_override or settings.band_auth_key).strip()
    if not uuid or not key:
        raise BandConfigError("BAND_UUID 或 BAND_AUTH_KEY 未配置")
    return uuid, key
