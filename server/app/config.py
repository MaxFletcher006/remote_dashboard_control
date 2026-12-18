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


settings = Settings()
