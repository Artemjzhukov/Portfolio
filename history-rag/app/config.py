"""Конфигурация микросервиса (pydantic-settings, читает .env)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- Qdrant / эмбеддинги (совместимы с core/database.py) ---
    qdrant_host: str = "localhost"
    qdrant_port: int = 6333
    qdrant_collection: str = "history_docs"
    embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"

    # --- LLM ---
    # openai: strict JSON Schema + Vision OCR. ollama: локальный OpenAI-совместимый сервер.
    # Любой OpenAI-совместимый провайдер (напр. OpenRouter) — через llm_base_url.
    llm_provider: Literal["openai", "ollama"] = "openai"
    openai_api_key: str = ""
    deepseek_api_key: str = Field(
        default="",
        description="Ключ DeepSeek (DEEPSEEK_API_KEY), если оценка идёт через api.deepseek.com. "
        "В файлы и логи не пишется.",
    )
    llm_base_url: str = Field(
        default="",
        description="OpenAI-совместимый endpoint, напр. https://openrouter.ai/api/v1. Пусто = api.openai.com.",
    )
    llm_model: str = Field(
        default="",
        description="Явное имя модели оценки (LLM_MODEL), напр. deepseek-chat. "
        "Пусто = openai_eval_model (openai) / ollama_model (ollama).",
    )
    llm_temperature: float = Field(
        default=0.0,
        description="Температура LLM-оценки. 0.0 — воспроизводимость вердиктов.",
    )
    llm_strict_json: bool = Field(
        default=True,
        description="Strict JSON Schema (Structured Outputs). Для провайдеров без поддержки (часть моделей OpenRouter) — false: json_object + схема в промпте.",
    )
    openai_eval_model: str = "gpt-4o"      # оценка ЕГЭ по критериям
    openai_ocr_model: str = "gpt-4o"       # распознавание почерка (нужна Vision-модель)
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3:8b"

    # --- Извлечение текста ---
    min_extracted_chars: int = 40          # меньше текста в PDF -> считаем сканом -> OCR
    ocr_confidence_threshold: float = 0.6  # ниже — сегмент перепроверяется вторым проходом
    max_file_mb: int = 25

    @property
    def ocr_is_vision_capable(self) -> bool:
        return self.llm_provider == "openai"

    # --- Выбор активного провайдера, ключа и модели (для отчётов и live-прогона) ---

    @property
    def llm_endpoint(self) -> str:
        """Фактический base_url: ollama → локальный сервер, иначе llm_base_url или api.openai.com."""
        if self.llm_provider == "ollama":
            return f"{self.ollama_base_url.rstrip('/')}/v1"
        return self.llm_base_url.strip() or "https://api.openai.com/v1"

    @property
    def llm_provider_label(self) -> str:
        """Имя провайдера для отчёта: deepseek / openrouter / openai / ollama / хост endpoint."""
        if self.llm_provider == "ollama":
            return "ollama"
        endpoint = self.llm_endpoint.lower()
        if "deepseek" in endpoint:
            return "deepseek"
        if "openrouter" in endpoint:
            return "openrouter"
        if "api.openai.com" in endpoint:
            return "openai"
        host = endpoint.split("://", 1)[-1].split("/", 1)[0]
        return host or "openai-compatible"

    @property
    def llm_api_key(self) -> str:
        """Ключ только для активного endpoint; чужой ключ не подставляется.

        DeepSeek endpoint использует только ``DEEPSEEK_API_KEY``; остальные
        OpenAI-совместимые endpoint (OpenAI, OpenRouter, кастомный) — только
        ``OPENAI_API_KEY``. Для локального Ollama ключ не требуется и не
        передаётся. Если своего ключа нет, возвращается пустая строка, и
        ``live_blockers`` блокирует живой прогон. Ключ в отчёт и логи не
        попадает.
        """
        if self.llm_provider == "ollama":
            return ""
        if "deepseek" in self.llm_endpoint.lower():
            return self.deepseek_api_key.strip()
        return self.openai_api_key.strip()

    @property
    def llm_model_name(self) -> str:
        """Имя модели оценки: LLM_MODEL, иначе openai_eval_model / ollama_model."""
        if self.llm_model.strip():
            return self.llm_model.strip()
        if self.llm_provider == "ollama":
            return self.ollama_model
        return self.openai_eval_model

    # --- Оценка ЕГЭ ---
    consistency_votes: int = 1             # >1: медиана из N голосов для спорных критериев
    criteria_dir: Path = Path("data/criteria")
    answer_keys_dir: Path = Path("data/answer_keys")  # эталоны: {subject_id}.json
    materials_dir: Path = Path("data/materials")  # материалы тем учителя: {subject_id}.json
    knowledge_base_dir: Path = Path("data/kb")  # база знаний: формат КИМ по годам, типы заданий

    # --- RAG-рекомендации ---
    rag_top_k: int = 5
    rag_min_score: float = 0.35            # ниже — чанк считается нерелевантным

    # --- Медиа (фото людей/карты в корпусе) ---
    media_dir: Path = Path("data/media")   # сюда upload_corpus копирует изображения
    public_media_url: str = Field(
        default="",
        description="Публичный базовый URL для ссылок на изображения, напр. http://localhost:8000/media. "
        "Пусто — в отчётах используется относительный путь.",
    )
    public_base_url: str = Field(
        default="",
        description="Публичный базовый URL сервиса для ссылок в уведомлениях, напр. https://app.example. "
        "Пусто — в API возвращаются относительные пути.",
    )

    # --- API ---
    api_key: str = ""                      # shared secret для n8n; пусто = авторизация выключена
    jobs_db_path: str = "assessment_jobs.db"  # SQLite store джоб (idempotency/аудит)

    # --- Фоновый синк результатов (фаза 8) ---
    # Generic HTTPS-эндпоинты, принимающие JSON NotionSyncPayload / TelegramResultMessage.
    # На практике это webhook'и n8n-релея (он уже умеет доставлять в Notion/Telegram),
    # поэтому прямой вызов Telegram Bot API здесь не зашит. Пусто = синк выключен.
    notion_webhook_url: str = Field(
        default="",
        description="Куда POST'ить NotionSyncPayload после оценки. Пусто = не отправлять.",
    )
    telegram_webhook_url: str = Field(
        default="",
        description="Куда POST'ить TelegramResultMessage после оценки. Пусто = не отправлять.",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
