"""Langues, prompts système et tables de correspondance."""

from __future__ import annotations

import re

APP_VERSION = "1.0.0"
MAX_DB_TEXT = 5000
MAX_SYNTH_CHARS = 2000

# code -> (libellé, drapeau, variante régionale par défaut)
LANGUAGES: dict[str, dict[str, str | None]] = {
    "fr": {"label": "Français", "flag": "🇫🇷", "variant": None},
    "es": {"label": "Espagnol (République dominicaine)", "flag": "🇩🇴", "variant": "es-DO"},
    "en": {"label": "Anglais", "flag": "🇬🇧", "variant": None},
    "it": {"label": "Italien", "flag": "🇮🇹", "variant": None},
    "de": {"label": "Allemand", "flag": "🇩🇪", "variant": None},
    "pt": {"label": "Portugais (Brésil)", "flag": "🇧🇷", "variant": "pt-BR"},
    "ar": {"label": "Arabe", "flag": "🇸🇦", "variant": None},
    "zh": {"label": "Chinois", "flag": "🇨🇳", "variant": None},
    "ru": {"label": "Russe", "flag": "🇷🇺", "variant": None},
    "ja": {"label": "Japonais", "flag": "🇯🇵", "variant": None},
    "nl": {"label": "Néerlandais", "flag": "🇳🇱", "variant": None},
    "pl": {"label": "Polonais", "flag": "🇵🇱", "variant": None},
    "tr": {"label": "Turc", "flag": "🇹🇷", "variant": None},
    "ko": {"label": "Coréen", "flag": "🇰🇷", "variant": None},
}

# Vitesse de prononciation (§3 ter)
SPEED_CHOICES = (0.85, 0.92, 1.0, 1.08)  # proposées par /vitesse
SPEED_MIN, SPEED_MAX = 0.7, 1.2  # bornes acceptées (API) = plage ElevenLabs
# Modèles mesurés comme ignorant voice_settings.speed : atempo y est appliqué en mode native.
MODELS_IGNORING_SPEED = {"eleven_v4"}
# Modèles qui refusent language_code.
MODELS_WITHOUT_LANGUAGE_CODE = {"eleven_multilingual_v2"}

# Langues que eleven_multilingual_v2 sait prononcer (sous-ensemble utile ici).
TTS_SUPPORTED = {"fr", "es", "en", "it", "de", "pt", "ar", "zh", "ru", "ja", "nl", "pl", "tr", "ko"}

# Nom de la langue (utilisé dans le prompt pour lever toute ambiguïté).
LANG_NAMES_FR = {
    "fr": "français",
    "es": "espagnol",
    "en": "anglais",
    "it": "italien",
    "de": "allemand",
    "pt": "portugais du Brésil",
    "ar": "arabe",
    "zh": "chinois (mandarin, caractères simplifiés)",
    "ru": "russe",
    "ja": "japonais",
    "nl": "néerlandais",
    "pl": "polonais",
    "tr": "turc",
    "ko": "coréen",
}

# Whisper (verbose_json) renvoie un nom de langue en anglais.
WHISPER_NAME_TO_CODE = {
    "french": "fr",
    "spanish": "es",
    "english": "en",
    "italian": "it",
    "german": "de",
    "portuguese": "pt",   # « brazilian portuguese » est normalisé côté appelant
    "arabic": "ar",
    "chinese": "zh",
    "russian": "ru",
    "japanese": "ja",
    "dutch": "nl",
    "polish": "pl",
    "turkish": "tr",
    "korean": "ko",
}

# ElevenLabs Scribe renvoie un code ISO 639-3.
ISO3_TO_CODE = {
    "fra": "fr",
    "spa": "es",
    "eng": "en",
    "ita": "it",
    "deu": "de",
    "ger": "de",
    "por": "pt",
    "ara": "ar",
    "zho": "zh",
    "cmn": "zh",
    "rus": "ru",
    "jpn": "ja",
    "nld": "nl",
    "pol": "pl",
    "tur": "tr",
    "kor": "ko",
}

TRANSLATION_SYSTEM_PROMPT = (
    "Tu es un traducteur professionnel. Traduis le texte de {source} vers {target}.\n"
    "Contraintes : conserve le registre et le ton ; ne traduis pas les noms propres, "
    "marques et adresses ; ne commente jamais ; ne réponds QUE par la traduction, sans "
    "guillemets ni préambule ; si le texte est déjà dans la langue cible, renvoie-le tel quel."
)

VARIANT_INSTRUCTIONS = {
    "es-DO": (
        "\nVariante imposée : produis un espagnol neutre d'Amérique latine, tel qu'il est "
        "parlé en République dominicaine (Saint-Domingue). N'utilise jamais « vosotros » ni "
        "de tournures péninsulaires ; emploie « ustedes » au pluriel ; préfère le lexique "
        "courant caribéen quand il diffère (« carro » plutôt que « coche », « celular » plutôt "
        "que « móvil », « jugo » plutôt que « zumo ») ; tutoiement avec « tú » ; pas d'argot "
        "marqué ni de registre trop familier."
    ),
    "pt-BR": (
        "\nVariante imposée : produis un portugais du Brésil (norme de São Paulo / Rio), "
        "jamais un portugais européen. N'utilise pas « tu » ni « vós » : emploie « você » "
        "(et « vocês » au pluriel) ; préfère le lexique et les tournures brésiliennes "
        "(« celular », « ônibus », « geladeira », « a gente » à l'oral courant, "
        "« café da manhã ») ; gérondif progressif (« está falando ») plutôt que "
        "« está a falar » ; orthographe de l'Accord orthographique de 1990 ; "
        "pas d'argot marqué ni de registre trop familier."
    ),
}

AUTO_SOURCE_LABEL = "la langue d'origine (détecte-la toi-même)"


def lang_label(code: str) -> str:
    if code == "auto":
        return "Détection auto"
    info = LANGUAGES.get(code)
    return str(info["label"]) if info else code


def lang_flag(code: str) -> str:
    info = LANGUAGES.get(code)
    return str(info["flag"]) if info else "🌐"


def default_variant(code: str) -> str | None:
    info = LANGUAGES.get(code)
    return info["variant"] if info else None  # type: ignore[return-value]


def resolve_lang(value: str | None, *, allow_auto: bool = False) -> str | None:
    """Accepte un code (« es »), un code régional (« es-DO ») ou un libellé (« Espagnol »)."""
    if not value:
        return None
    v = value.strip()
    low = v.lower()
    if low == "auto":
        return "auto" if allow_auto else None
    if low in LANGUAGES:
        return low
    base = low.split("-")[0].split("_")[0]
    if base in LANGUAGES:
        return base
    for code, info in LANGUAGES.items():
        label = str(info["label"]).lower()
        if low == label or label.startswith(low) or low == LANG_NAMES_FR.get(code, ""):
            return code
    if low in WHISPER_NAME_TO_CODE:
        return WHISPER_NAME_TO_CODE[low]
    return None


def build_translation_prompt(source: str, target: str, target_variant: str | None) -> str:
    source_label = AUTO_SOURCE_LABEL if source == "auto" else LANG_NAMES_FR.get(source, source)
    target_label = LANG_NAMES_FR.get(target, target)
    prompt = TRANSLATION_SYSTEM_PROMPT.format(source=source_label, target=target_label)
    # La variante est indexée par langue cible : ne l'appliquer que si elle correspond
    # (sinon une variante par défaut d'une autre langue polluerait la consigne).
    variant = target_variant if target_variant and target_variant.split("-")[0] == target else None
    if variant in VARIANT_INSTRUCTIONS:
        prompt += VARIANT_INSTRUCTIONS[variant]
    return prompt


# --- Heuristique locale de détection (entrée texte, sans STT) ---------------
_STOPWORDS = {
    "fr": set(
        "le la les de des et je tu est pas que une un pour avec nous vous ce ça c'est suis "
        "bonjour merci dans".split()
    ),
    "es": set(
        "el los las y que es por una un con para yo tú usted está hola gracias pero muy "
        "como qué del".split()
    ),
    "en": set(
        "the and is are you i to of it that for with hello thanks please what this have "
        "my your".split()
    ),
    "it": set("il lo gli di che è non per una sono ciao grazie come con della questo".split()),
    "de": set("der die das und ist ich nicht du sie ein eine mit danke hallo für auf".split()),
    "pt": set("o os as e que não uma um com para eu você obrigado olá está muito br celular ônibus "
              "geladeira açaí legal vocês também porque".split()),
}


def guess_language(text: str) -> str | None:
    if re.search(r"[؀-ۿ]", text):
        return "ar"
    if re.search(r"[぀-ヿ]", text):
        return "ja"
    if re.search(r"[가-힯]", text):
        return "ko"
    if re.search(r"[一-鿿]", text):
        return "zh"
    if re.search(r"[Ѐ-ӿ]", text):
        return "ru"
    words = re.findall(r"[\w']+", text.lower())
    if not words:
        return None
    scores = {code: sum(1 for w in words if w in sw) for code, sw in _STOPWORDS.items()}
    best = max(scores, key=lambda c: scores[c])
    return best if scores[best] > 0 else None
