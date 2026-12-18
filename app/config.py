from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from dataclasses import dataclass, field
from typing import Optional

class Settings(BaseSettings):
    USER_ID: str
    PASSWORD: str
    TOTP_SECRET: str
    API_KEY: str
    API_SECRET: str
    TELEGRAM_BOT_TOKEN: str
    TELEGRAM_CHAT_ID: str
    AUTH_BASE_URL: str = "https://flattrade.in"
    PI_HOST: str = "https://piconnect.flattrade.in/PiConnectAPI/"
    PI_WEBSOCKET: str = "wss://piconnect.flattrade.in/PiConnectWSAPI/"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @field_validator("*", mode="before")
    @classmethod
    def strip_quotes_and_spaces(cls, v):
        if isinstance(v, str):
            return v.strip().strip('"').strip("'").strip()
        return v

settings = Settings()

@dataclass
class ScalperConfig:
    lots: int = 1
    entry_offset: float = 0.05
    sl_points: float = 1.00
    target_points: float = 0.50
    trail_trigger: float = 0.50
    trail_step: float = 0.05
    target_from_ltp: bool = True
    entry_timeout_sec: int = 15
    tick_size: float = 0.05
    square_off_time: str = "15:15"

@dataclass
class BotState:
    jkey: Optional[str] = None
    running: bool = False
    state: str = "IDLE"
    active_symbol: Optional[str] = None
    active_token: Optional[str] = None
    exchange: str = "NFO"
    lot_size: int = 1
    current_ltp: float = 0.0
    entry_order_id: Optional[str] = None
    sl_order_id: Optional[str] = None
    entry_price: float = 0.0
    sl_price: float = 0.0
    target_price: float = 0.0
    trail_mode: bool = False
    trail_activated: bool = False
    peak_ltp: float = 0.0
    trades_won: int = 0
    session_points: float = 0.0
    session_gross_inr: float = 0.0
    session_taxes_inr: float = 0.0
    session_net_inr: float = 0.0
    config: ScalperConfig = field(default_factory=ScalperConfig)

bot_state = BotState()
