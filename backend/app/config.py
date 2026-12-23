from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    database_url: str = "postgresql://user:pass@localhost:5432/simplebaby"
    environment: str = "development"
    # Sign in with Google (OAuth client of type "Web application")
    google_client_id: str = ""
    google_client_secret: str = ""
    # Local development only: "Sign in with Google" signs in a test user without Google
    dev_login: bool = False
    # CORS origins - comma-separated list of allowed origins
    cors_origins: str = "http://localhost:5173,http://localhost:3000"
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    stripe_price_monthly: str = ""
    stripe_price_yearly: str = ""
    # VAPID keys for Web Push notifications
    vapid_private_key: str = ""
    vapid_public_key: str = ""
    vapid_contact_email: str = "support@heybub.app"
    # Sentry error monitoring
    sentry_dsn: str = ""
    # Groq API for voice intent parsing
    groq_api_key: str = ""
    # Telegram bot
    telegram_bot_token: str = ""
    # Admin API key for protected operations (migrations etc.)
    admin_api_key: str = ""

    @model_validator(mode="after")
    def refuse_dev_login_in_production(self):
        if self.dev_login and self.environment in ("prod", "production", "staging"):
            raise ValueError("DEV_LOGIN must not be enabled in production")
        return self

    class Config:
        env_file = ".env"
        case_sensitive = False
        # Unknown keys in .env must not crash startup
        extra = "ignore"


@lru_cache
def get_settings() -> Settings:
    return Settings()
