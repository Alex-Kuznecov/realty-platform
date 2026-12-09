"""Настройки приложения. Значения берутся из переменных окружения или файла .env."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="REALTY_")

    database_url: str = "postgresql+psycopg://realty:realty@localhost:5432/realty"

    # Регионы, по которым собираем данные. На пилоте — только Нижегородская область.
    regions: list[str] = ["52"]

    # Почта для писем регистрации (внешний SMTP-сервис).
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_user: str = ""
    smtp_password: str = ""

    # Распознавание фото на пилоте отложено.
    ocr_enabled: bool = False


settings = Settings()
