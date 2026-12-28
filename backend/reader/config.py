"""Runtime settings, read from environment variables with sensible local defaults."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    user_agent: str
    request_gap_seconds: float = 2.0     # F-8: at least 2 s between requests to one host
    request_timeout_seconds: float = 30.0
    max_retries: int = 3                 # F-8: exponential backoff, at most 3 tries
    first_run_limit: int = 10            # F-6: a new source only brings in its 10 newest posts
    max_new_per_run: int = 20            # cap article fetches per source per run
    # "Finished" (PRD 16.5), computed from raw read_tick events at query time
    finished_scroll_blog: float = 0.9
    finished_scroll_paper: float = 0.8
    finished_time_share: float = 0.3     # of the estimated reading time
    finished_min_seconds: float = 30.0
    web_dir: Path = Path(__file__).resolve().parents[2] / "web" / "dist"   # built by `npm run build`
    allowed_hosts: tuple[str, ...] = ()  # names the API answers to, besides localhost
    chatgpt_file: Path = Path(os.path.expanduser("~/.config/tech-reader/chatgpt.json"))  # written by `reader chatgpt sign-in`
    chatgpt_model: str = ""              # empty: the first one OpenAI offers the account
    translate_model: str = "gpt-6.1-terra"
    default_fetch_interval_min: int = 120  # F-1: every 2 hours unless the source says otherwise

    @property
    def db_path(self) -> Path:
        return self.data_dir / "reader.db"

    @property
    def blob_dir(self) -> Path:
        return self.data_dir / "blobs"

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            data_dir=Path(os.environ.get("READER_DATA_DIR", "./data")).resolve(),
            user_agent=os.environ.get(
                "READER_USER_AGENT",
                "PersonalTechReader/0.1 (single-user RSS reader; contact via GitHub)"),
            web_dir=Path(os.environ.get("READER_WEB_DIR", cls.web_dir)).resolve(),
            allowed_hosts=tuple(h.strip().lower() for h in os.environ.get("READER_ALLOWED_HOSTS", "").split(",")
                                if h.strip()),
            chatgpt_file=Path(os.environ.get("READER_CHATGPT_FILE", cls.chatgpt_file)),
            chatgpt_model=os.environ.get("READER_CHATGPT_MODEL", ""),
            translate_model=os.environ.get("READER_TRANSLATE_MODEL", cls.translate_model),
            request_gap_seconds=float(os.environ.get("READER_REQUEST_GAP_SECONDS", "2.0")),
        )
