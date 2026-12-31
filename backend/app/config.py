"""Runtime configuration for the Auvora Wellness CRM backend."""

from functools import lru_cache
from urllib.parse import urlparse

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


def _uses_postgresql(database_url: str) -> bool:
    try:
        return make_url(database_url).get_backend_name() == "postgresql"
    except ArgumentError:
        return False


def _is_https_origin(origin: str) -> bool:
    parsed = urlparse(origin)
    return (
        parsed.scheme == "https"
        and bool(parsed.hostname)
        and parsed.username is None
        and parsed.password is None
        and not parsed.path
        and not parsed.params
        and not parsed.query
        and not parsed.fragment
    )


class Settings(BaseSettings):
    """Environment-driven settings.

    No secret has a usable default: an unconfigured deployment fails closed
    rather than silently accepting unauthenticated traffic.
    """

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Auvora Wellness CRM"
    environment: str = "development"
    database_url: str = "postgresql+psycopg://auvora_app:auvora_app@localhost:5432/auvora_wellness"
    migration_database_url: str = ""
    backup_database_url: str = ""
    demo_organization_slug: str = ""
    clerk_issuer: str = ""
    clerk_audience: str = ""
    clerk_jwks_ttl_seconds: int = 3600
    clerk_secret_key: str = ""
    clerk_api_base: str = "https://api.clerk.com"
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    stripe_api_base: str = "https://api.stripe.com"
    communications_delivery_mode: str = "local"
    communications_dispatch_interval_seconds: int = 0
    communications_email_from: str = ""
    resend_api_key: str = ""
    resend_api_base: str = "https://api.resend.com"
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_from_number: str = ""
    twilio_api_base: str = "https://api.twilio.com"
    twilio_webhook_url: str = ""
    briefing_delivery_hour: int = 7
    stripe_publishable_key: str = ""
    card_payments_mode: str = "stripe"
    quickbooks_client_id: str = ""
    quickbooks_client_secret: str = ""
    quickbooks_environment: str = "sandbox"
    quickbooks_redirect_uri: str = ""
    quickbooks_token_key: str = ""
    quickbooks_sync_interval_seconds: int = 0
    openai_api_key: str = ""
    openai_model: str = "gpt-4.1-mini"
    openai_api_base: str = "https://api.openai.com"
    allowed_origins: str = "http://localhost:5173"
    allowed_hosts: str = "localhost,127.0.0.1,testserver,backend"
    allow_development_identity: bool = True

    @property
    def is_production(self) -> bool:
        return self.environment.lower() in {"production", "prod"}

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]

    @property
    def trusted_hosts(self) -> list[str]:
        return [host.strip() for host in self.allowed_hosts.split(",") if host.strip()]

    @property
    def schema_database_url(self) -> str:
        """Connection used for schema migrations only."""
        return self.migration_database_url or self.database_url

    @property
    def development_identity_enabled(self) -> bool:
        """Unauthenticated development identities are never allowed in production."""
        return self.allow_development_identity and not self.is_production

    def validate_runtime(self) -> None:
        if not self.is_production:
            return

        errors: list[str] = []
        if not _uses_postgresql(self.database_url):
            errors.append("DATABASE_URL must use PostgreSQL in production")
        if not self.migration_database_url:
            errors.append("MIGRATION_DATABASE_URL is required in production")
        elif not _uses_postgresql(self.migration_database_url):
            errors.append("MIGRATION_DATABASE_URL must use PostgreSQL in production")
        elif self.migration_database_url == self.database_url:
            errors.append("Migration and application database roles must be separate")
        if not self.clerk_issuer:
            errors.append("CLERK_ISSUER is required in production")
        if not self.clerk_audience:
            errors.append("CLERK_AUDIENCE is required in production")
        if self.allow_development_identity:
            errors.append("Development identities must be disabled in production")
        if not self.cors_origins:
            errors.append("ALLOWED_ORIGINS is required in production")
        elif any(not _is_https_origin(origin) for origin in self.cors_origins):
            errors.append("Production CORS origins must be explicit HTTPS origins")
        if not self.trusted_hosts or any("*" in host for host in self.trusted_hosts):
            errors.append("ALLOWED_HOSTS must explicitly list production hosts")

        if self.quickbooks_client_id and not self.quickbooks_token_key:
            errors.append("QUICKBOOKS_TOKEN_KEY is required when QuickBooks is configured")
        if self.quickbooks_environment not in {"sandbox", "production"}:
            errors.append("QUICKBOOKS_ENVIRONMENT must be sandbox or production")

        if errors:
            raise RuntimeError("; ".join(errors))


@lru_cache
def get_settings() -> Settings:
    return Settings()
