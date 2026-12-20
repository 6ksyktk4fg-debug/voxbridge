"""Configuration lue exclusivement depuis l'environnement (Pydantic Settings)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    data_dir: Path = Path("/data")
    port: int = 8080
    log_level: str = "INFO"

    telegram_bot_token: str = ""
    allowed_telegram_ids: str = ""
    telegram_mode: str = "polling"

    openai_api_key: str = ""
    stt_provider: str = "openai"
    stt_model: str = "whisper-1"
    stt_language_hint: str = "fr"

    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com/v1"
    translate_provider: str = "deepseek"
    # Noms de modèles par défaut (production 2026) : vérifiez les identifiants de
    # modèles disponibles chez votre fournisseur et ajustez si besoin.
    translate_model: str = "deepseek-flash"
    translate_model_fallback: str = "deepseek-v4-pro"
    openai_translate_model: str = "gpt-4o-mini"

    elevenlabs_api_key: str = ""
    eleven_voice_id_own: str = ""
    eleven_voice_id_other: str = ""
    # Idem pour les modèles ElevenLabs : vérifiez les identifiants chez le fournisseur.
    eleven_tts_model: str = "eleven_v4"
    eleven_tts_model_stable: str = "eleven_multilingual_v2"
    eleven_tts_model_fast: str = "eleven_flash_v2_5"
    # Langue du propriétaire : sert au sens inverse automatique (un vocal reçu dans une
    # autre langue est traduit vers celle-ci avec la voix neutre).
    owner_language: str = "fr"
    auto_reverse: bool = True

    tts_speed_mode: str = "post"
    tts_speed: float = 0.92
    eleven_tts_speed_native: float = 0.85
    eleven_stt_model: str = "scribe_v2"

    # --- Pont Matrix / Signal : envoi de notes vocales anonymisées ---
    matrix_hs: str = ""
    matrix_token: str = ""
    # Vide -> eleven_voice_id_other (voix étrangère, jamais le clone du propriétaire)
    matrix_signal_voice_id: str = ""
    # WhatsApp : filtre des salons proposés par /anon (vide = tous).
    # Les salons Signal ne sont jamais filtrés.
    matrix_anon_wa_whitelist: str = ""
    # Libellés des comptes du pont Signal, « aci=libellé » séparés par des virgules.
    # Le pont peut porter plusieurs numéros : le suffixe évite de confondre deux
    # conversations homonymes (« Saas · compte 2 »).
    matrix_signal_account_labels: str = ""

    web_access_token: str = ""
    # Jeton dédié claviers/raccourcis (/tr), révocable seul.
    link_token: str = ""
    # URL publique de base, ex. https://voxbridge.example.com
    public_base_url: str = ""
    admin_token: str = ""
    max_audio_mb: int = 20
    max_audio_seconds: int = 300
    audio_ttl_hours: int = 24
    default_source_lang: str = "auto"
    default_target_lang: str = "es"
    conversation_mode: bool = False

    http_timeout_s: float = 60.0

    @field_validator(
        "telegram_bot_token",
        "openai_api_key",
        "deepseek_api_key",
        "elevenlabs_api_key",
        "eleven_voice_id_own",
        "eleven_voice_id_other",
        "matrix_token",
        "web_access_token",
        "admin_token",
        mode="before",
    )
    @classmethod
    def _strip(cls, v: object) -> object:
        return v.strip() if isinstance(v, str) else v

    # ---- dérivés -------------------------------------------------------
    @property
    def allowed_ids(self) -> set[int]:
        ids: set[int] = set()
        for part in self.allowed_telegram_ids.replace(";", ",").split(","):
            part = part.strip()
            if part.lstrip("-").isdigit():
                ids.add(int(part))
        return ids

    @property
    def owner_tg_id(self) -> int:
        """Utilisateur « propriétaire » partagé par la PWA et le bot (premier ID autorisé)."""
        for part in self.allowed_telegram_ids.split(","):
            part = part.strip()
            if part.lstrip("-").isdigit():
                return int(part)
        return 0

    @property
    def max_audio_bytes(self) -> int:
        return self.max_audio_mb * 1024 * 1024

    @property
    def audio_dir(self) -> Path:
        return self.data_dir / "audio"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"

    @property
    def clone_dir(self) -> Path:
        return self.data_dir / "clone"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "voxbridge.db"

    @property
    def stt_configured(self) -> bool:
        if self.stt_provider == "elevenlabs":
            return bool(self.elevenlabs_api_key)
        return bool(self.openai_api_key)

    @property
    def translate_configured(self) -> bool:
        if self.translate_provider == "openai":
            return bool(self.openai_api_key)
        return bool(self.deepseek_api_key)

    @property
    def tts_configured(self) -> bool:
        return bool(self.elevenlabs_api_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()
