from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    admin_username: str = "admin"
    admin_password_hash: str
    jwt_secret: str
    jwt_ttl_minutes: int = 480
    db_path: str = "labdash.db"
    command_timeout: float = 10.0      # seconds to wait for the PC to acknowledge a command
    heartbeat_interval: int = 20       # told to agents on connect
    heartbeat_timeout: int = 60        # drop agents silent for longer than this
    occupancy_ttl: float = 10.0        # room becomes UNKNOWN after this many seconds of silence
    vacancy_seconds: float = 600.0     # server-side uninterrupted-zero time before a room counts as empty
    wall_age: float = 5.0              # max clock difference between a sensor and this server


settings = Settings()
