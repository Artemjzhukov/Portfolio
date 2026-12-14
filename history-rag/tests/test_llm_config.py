"""Настройка провайдера LLM (DeepSeek через base_url) без правок оценивания.

Проверяется только выбор ключа / модели / провайдера и то, что клиент создаётся
без сетевого вызова. Логика оценивания (``app/services/checker_ege.py``,
``app/rules.py``) здесь не участвует.
"""

from __future__ import annotations

from app.config import Settings
from app.services.llm import OpenAIJSONClient

DEEPSEEK = {
    "llm_provider": "openai",
    "llm_base_url": "https://api.deepseek.com",
    "llm_model": "deepseek-chat",
    "llm_strict_json": False,
    "llm_temperature": 0.0,
}


def deepseek_settings(**overrides) -> Settings:
    payload = {**DEEPSEEK, "openai_api_key": "", "deepseek_api_key": "deepseek-test-key"}
    payload.update(overrides)
    return Settings(**payload)


class TestDeepSeekSettings:
    def test_provider_and_endpoint_are_derived_from_base_url(self) -> None:
        settings = deepseek_settings()
        assert settings.llm_provider_label == "deepseek"
        assert settings.llm_endpoint == "https://api.deepseek.com"

    def test_deepseek_endpoint_uses_only_deepseek_key(self) -> None:
        settings = deepseek_settings(
            openai_api_key="openai-test-key", deepseek_api_key="deepseek-test-key"
        )
        assert settings.llm_api_key == "deepseek-test-key"

    def test_deepseek_endpoint_never_falls_back_to_openai_key(self) -> None:
        settings = deepseek_settings(openai_api_key="openai-test-key", deepseek_api_key="")
        assert settings.llm_api_key == ""

    def test_openai_endpoint_never_falls_back_to_deepseek_key(self) -> None:
        settings = Settings(
            llm_provider="openai",
            llm_base_url="",
            llm_model="",
            openai_api_key="",
            deepseek_api_key="deepseek-test-key",
        )
        assert settings.llm_provider_label == "openai"
        assert settings.llm_api_key == ""

    def test_explicit_model_is_used(self) -> None:
        assert deepseek_settings().llm_model_name == "deepseek-chat"

    def test_openai_is_default_provider(self) -> None:
        settings = Settings(
            llm_provider="openai",
            llm_base_url="",
            llm_model="",
            llm_strict_json=True,
            llm_temperature=0.0,
            openai_api_key="openai-test-key",
            deepseek_api_key="deepseek-test-key",
        )
        assert settings.llm_provider_label == "openai"
        assert settings.llm_endpoint == "https://api.openai.com/v1"
        assert settings.llm_api_key == "openai-test-key"
        assert settings.llm_model_name == settings.openai_eval_model

    def test_placeholder_key_does_not_fall_back_to_foreign_key(self) -> None:
        settings = deepseek_settings(
            openai_api_key="openai-test-key", deepseek_api_key="not-set"
        )
        assert settings.llm_api_key == "not-set"

    def test_ollama_keeps_its_own_model_and_endpoint(self) -> None:
        settings = Settings(
            llm_provider="ollama",
            llm_model="",
            llm_base_url="",
            openai_api_key="openai-test-key",
            deepseek_api_key="deepseek-test-key",
            ollama_base_url="http://localhost:11434",
            ollama_model="llama3:8b",
        )
        assert settings.llm_provider_label == "ollama"
        assert settings.llm_endpoint == "http://localhost:11434/v1"
        assert settings.llm_model_name == "llama3:8b"
        assert settings.llm_api_key == ""
        client = OpenAIJSONClient(settings)
        assert client.model == "llama3:8b"
        assert client.strict is False
        assert client._client.api_key == "not-set"
        assert str(client._client.base_url).rstrip("/") == "http://localhost:11434/v1"

    def test_ollama_explicit_llm_model_overrides_ollama_model(self) -> None:
        settings = Settings(
            llm_provider="ollama",
            llm_model="qwen2.5:7b",
            llm_base_url="https://api.deepseek.com",  # для ollama игнорируется
            ollama_base_url="http://localhost:11434",
            ollama_model="llama3:8b",
        )
        assert settings.llm_provider_label == "ollama"
        assert settings.llm_endpoint == "http://localhost:11434/v1"
        assert settings.llm_model_name == "qwen2.5:7b"


class TestClientWithoutNetwork:
    def test_deepseek_client_is_non_strict_with_explicit_model(self) -> None:
        client = OpenAIJSONClient(deepseek_settings())
        assert client.strict is False
        assert client.model == "deepseek-chat"
        assert client.temperature == 0.0
        assert str(client._client.base_url).rstrip("/") == "https://api.deepseek.com"

    def test_non_strict_external_endpoint_does_not_fall_back_to_ollama_model(self) -> None:
        settings = deepseek_settings(
            llm_base_url="https://openrouter.ai/api/v1",
            llm_model="",
            llm_strict_json=False,
            openai_api_key="openrouter-test-key",
            deepseek_api_key="",
            ollama_model="ollama-must-not-be-used",
        )
        client = OpenAIJSONClient(settings)
        assert client.strict is False
        assert client.model == settings.openai_eval_model
        assert client.model != "ollama-must-not-be-used"
        assert str(client._client.base_url).rstrip("/") == "https://openrouter.ai/api/v1"

    def test_explicit_model_argument_overrides_settings(self) -> None:
        client = OpenAIJSONClient(deepseek_settings(), model="deepseek-reasoner")
        assert client.model == "deepseek-reasoner"


class TestProductionPipelineModel:
    """Боевой пайплайн: без LLM_MODEL модель оценки остаётся прежней."""

    def test_pipeline_without_llm_model_uses_openai_eval_model(self, monkeypatch) -> None:
        from app import main as main_module

        settings = Settings(
            llm_provider="openai",
            llm_base_url="",
            llm_model="",
            llm_strict_json=True,
            llm_temperature=0.0,
            openai_api_key="openai-test-key",
            deepseek_api_key="",
            openai_eval_model="gpt-4o-eval-legacy",
            openai_ocr_model="gpt-4o-ocr",
        )
        monkeypatch.setattr(main_module, "get_settings", lambda: settings)
        main_module._build_pipeline.cache_clear()
        try:
            pipeline = main_module._build_pipeline()
            assert settings.llm_model_name == settings.openai_eval_model
            assert pipeline.ege.llm.model == "gpt-4o-eval-legacy"
            assert pipeline.ege.llm.strict is True
            assert pipeline.extraction.llm.model == "gpt-4o-ocr"
        finally:
            main_module._build_pipeline.cache_clear()

    def test_pipeline_with_llm_model_uses_explicit_override(self, monkeypatch) -> None:
        from app import main as main_module

        settings = Settings(
            llm_provider="openai",
            llm_base_url="https://api.deepseek.com",
            llm_model="deepseek-chat",
            llm_strict_json=False,
            llm_temperature=0.0,
            openai_api_key="",
            deepseek_api_key="deepseek-test-key",
            openai_eval_model="gpt-4o-eval-legacy",
            openai_ocr_model="gpt-4o-ocr",
        )
        monkeypatch.setattr(main_module, "get_settings", lambda: settings)
        main_module._build_pipeline.cache_clear()
        try:
            pipeline = main_module._build_pipeline()
            assert pipeline.ege.llm.model == "deepseek-chat"
            assert pipeline.ege.llm.strict is False
            assert pipeline.extraction.llm.model == "gpt-4o-ocr"
        finally:
            main_module._build_pipeline.cache_clear()
