"""Tous les libellés du bot VoxBridge (français, un emoji par ligne maximum)."""

from __future__ import annotations

from typing import Any

from ..constants import lang_flag, lang_label

BOT_NAME = "VoxBridge"

UNAUTHORIZED = "⛔ Accès non autorisé."
PROCESSING = "🎙️ Traitement…"
GENERATING = "🔊 Génération de l'audio…"
CANCELLED = "❌ Demande annulée, aucun crédit consommé."
ALREADY_DONE = "Cet audio a déjà été généré."
TOO_BIG = "📦 Fichier trop volumineux (max {mb} Mo)."
TOO_LONG = "⏳ Audio trop long ({sec} s, max {max} s)."
UNSUPPORTED = "Envoyez un message vocal, un fichier audio ou du texte."
EDIT_PROMPT = "✏️ Envoyez le texte corrigé de la traduction. L'audio sera régénéré."
EDIT_PLACEHOLDER = "Traduction corrigée"
CHOOSE_TARGET = "🌐 Langue cible :"
CHOOSE_SOURCE = "🗣️ Langue source :"
CHOOSE_JOB_LANG = "🌐 Nouvelle langue cible pour ce message :"
CHOOSE_CONV_B = "🔁 Langue de votre interlocuteur :"
NO_LAST_AUDIO = "Aucun audio récent disponible (purge après {ttl} h)."
NO_HISTORY = "Aucun échange pour l'instant."
AUDIO_CAPTION = "{flag} {lang}"
GENERIC_ERROR = "⚠️ Une erreur est survenue, réessayez."
JOB_NOT_FOUND = "Demande introuvable ou expirée."
DONE_SUFFIX = "✅ Audio généré."

HELP = (
    "ℹ️ VoxBridge traduit vos messages avec votre voix.\n"
    "Envoyez un vocal ou un texte : il est transcrit, traduit puis lu.\n"
    "/langue — langue cible\n"
    "/source — langue source\n"
    "/mode — vérification ou express\n"
    "/voix — ma voix ou voix neutre\n"
    "/vitesse — vitesse de prononciation\n"
    "/conversation — mode bilingue (/conversation reset)\n"
    "/cloner — créer votre voix\n"
    "/dernier — renvoyer le dernier audio\n"
    "/historique — 5 derniers échanges\n"
    "/credits — crédits ElevenLabs\n"
    "/stats — latences et consommation"
)

SPEED_LABELS = {0.85: "lent", 0.92: "défaut", 1.0: "normal", 1.08: "rapide"}
SPEED_MODE_LABELS = {"post": "après génération", "native": "native ElevenLabs"}
SPEED_INVALID = "Vitesse non reconnue."
CLONE_CONFIRM = (
    "⚠️ Un clone actif existe déjà.\n"
    "Le remplacer crée une nouvelle voix et consomme un slot du compte ElevenLabs.\n"
    "Confirmez-vous le remplacement ?"
)

MODE_LABELS = {"verify": "vérification", "express": "express"}
VOICE_LABELS = {"own": "ma voix", "other": "voix neutre"}

# --- clonage ---
CLONE_INTRO = (
    "🧬 Création de votre voix\n"
    "Envoyez 1 à 3 vocaux, 60 à 180 secondes de parole au total.\n"
    "Une seule voix, sans musique ni bruit, micro proche de la bouche.\n"
    "Parlez naturellement, comme dans vos messages habituels.\n"
    "/cloner annule et recommence."
)
CLONE_NO_KEY = "Clonage indisponible : la clé ElevenLabs n'est pas configurée sur le serveur."
CLONE_PROGRESS = "🎚️ {sec} s / 60 s minimum ({n}/3 échantillons)"
CLONE_READY = "✅ Assez d'échantillons ({sec} s). Vous pouvez créer votre voix."
CLONE_TOO_LONG_WARN = "Plus de 180 s : seuls ces échantillons seront utilisés, c'est suffisant."
CLONE_MAX_SAMPLES = (
    "⚠️ 3 échantillons reçus mais seulement {sec} s. Relancez /cloner avec des vocaux plus longs."
)
CLONE_WORKING = "🧬 Création de la voix en cours…"
CLONE_CANCELLED = "Clonage annulé, échantillons supprimés."
CLONE_ERRORS = {
    "too_short": "⏳ Échantillons trop courts : il faut au moins 60 s de parole continue.",
    "sample": "🔇 ElevenLabs a refusé l'échantillon : trop bruité, trop court ou plusieurs voix. "
    "Réessayez dans un endroit calme, micro proche.",
    "quota": "📛 Quota de voix atteint sur le compte ElevenLabs (3 slots). "
    "Supprimez une voix sur ElevenLabs puis relancez /cloner.",
    "tts_not_configured": CLONE_NO_KEY,
    "bad_audio": "🔇 Un échantillon est illisible. Relancez /cloner.",
}


def seconds(ms: int | float | None) -> str:
    return f"{(ms or 0) / 1000:.1f}".replace(".", ",") + " s"


def _clip(text: str, limit: int = 1500) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def auto_reverse_banner(detected: str | None, owner: str = "fr") -> str:
    """Bandeau affiché quand le vocal entrant a été traduit vers la langue du propriétaire."""
    return (
        f"🔁 Vocal entrant en {lang_label(detected or '?')} → traduit en "
        f"{lang_label(owner)}, voix neutre."
    )


def speed_value(value: float) -> str:
    return f"{value:.2f}".replace(".", ",")


def speed_line(value: float, mode: str) -> str:
    label = SPEED_LABELS.get(round(value, 2))
    suffix = f"{label}, " if label else ""
    return f"{speed_value(value)} ({suffix}{SPEED_MODE_LABELS.get(mode, mode)})"


def speed_menu(value: float, mode: str) -> str:
    return f"🐢 Vitesse de prononciation, active : {speed_line(value, mode)}"


def speed_set(value: float, mode: str) -> str:
    return f"🐢 Vitesse active : {speed_line(value, mode)}."


def welcome(st: dict[str, Any], own_ready: bool, speed: str = "") -> str:
    voice = VOICE_LABELS.get(st["voice"], st["voice"])
    lines = [
        f"👋 Bonjour, je suis {BOT_NAME}, votre traducteur vocal.",
        f"Source : {lang_label(st['source_lang'])}",
        f"Cible : {lang_label(st['target_lang'])}",
        f"Mode : {MODE_LABELS.get(st['mode'], st['mode'])}",
        f"Voix : {voice}",
    ]
    if speed:
        lines.append(f"Vitesse : {speed}")
    if st.get("conversation_mode"):
        lines.append(conversation_banner(st))
    if not own_ready:
        lines.append("🧬 Votre voix n'est pas encore clonée : lancez /cloner.")
    lines.append("Envoyez un vocal ou un texte pour commencer. /aide pour l'aide.")
    return "\n".join(lines)


def conversation_banner(st: dict[str, Any]) -> str:
    a, b = st["conv_lang_a"], st["conv_lang_b"]
    if st.get("conv_turn") == "b":
        return f"🔁 Tour : interlocuteur ({b} → {a}, voix neutre)"
    return f"🔁 Tour : vous ({a} → {b}, votre voix)"


def job_card(
    result: Any, banner: str | None = None, from_text: bool = False, footer: str | None = None
) -> str:
    src = result.detected_source_lang or "?"
    head = "✍️ Texte" if from_text else "🗣️ Entendu"
    lines = []
    if banner:
        lines.append(banner)
    lines += [
        f"{head} ({src}) : « {_clip(result.transcript)} »",
        f"{lang_flag(result.target_lang)} Traduit ({result.target_lang}) : "
        f"« {_clip(result.translation)} »",
    ]
    t = result.timings_ms or {}
    if t.get("stt"):
        lines.append(f"⏱️ {seconds(t.get('stt'))} + {seconds(t.get('translate'))}")
    else:
        lines.append(f"⏱️ {seconds(t.get('translate'))}")
    if footer:
        lines.append(footer)
    return "\n".join(lines)


def express_caption(result: Any, banner: str | None = None) -> str:
    lines = [banner] if banner else []
    lines += [
        f"🗣️ {_clip(result.transcript, 350)}",
        f"{lang_flag(result.target_lang)} {_clip(result.translation, 450)}",
    ]
    return "\n".join(lines)[:1024]


def error(message: str) -> str:
    return f"⚠️ {message}"


def mode_changed(mode: str) -> str:
    return f"⚙️ Mode : {MODE_LABELS.get(mode, mode)}."


def voice_changed(voice: str, own_ready: bool) -> str:
    msg = f"🎤 Voix : {VOICE_LABELS.get(voice, voice)}."
    if voice == "own" and not own_ready:
        msg += "\nVotre voix n'est pas encore clonée : lancez /cloner."
    return msg


def target_set(code: str) -> str:
    return f"{lang_flag(code)} Langue cible : {lang_label(code)}."


def source_set(code: str) -> str:
    return f"🗣️ Langue source : {lang_label(code)}."


def conversation_on(st: dict[str, Any]) -> str:
    return "Mode conversation activé.\n" + conversation_banner(st)


CONVERSATION_OFF = "Mode conversation désactivé."
CONVERSATION_RESET = "🔁 Tour remis à vous."


def clone_done(voice_id: str, remaining: int | None) -> str:
    lines = ["✅ Votre voix est créée.", f"voice_id : {voice_id}"]
    if remaining is not None:
        lines.append(f"Crédits restants : {remaining}")
    lines.append("Rappel : ce clone occupe un des 3 slots de voix du compte.")
    lines.append("Elle est utilisée dès maintenant pour « ma voix ».")
    return "\n".join(lines)


def credits(sub: dict[str, Any] | None, month_chars: int, error_msg: str | None = None) -> str:
    lines = []
    if sub:
        limit = sub.get("character_limit")
        used = sub.get("character_count")
        tier = sub.get("tier")
        if tier:
            lines.append(f"💳 Plan ElevenLabs : {tier}")
        if isinstance(limit, int | float) and isinstance(used, int | float):
            lines.append(f"Crédits restants : {int(limit - used)} / {int(limit)}")
        voices_used, voices_max = sub.get("voice_slots_used"), sub.get("voice_limit")
        if voices_max is not None:
            lines.append(
                f"Voix clonées : {voices_used if voices_used is not None else '?'} / {voices_max}"
            )
    elif error_msg:
        lines.append(error(error_msg))
    lines.append(f"Consommation estimée ce mois : {month_chars} caractères")
    return "\n".join(lines)


def history(jobs: list[dict[str, Any]]) -> str:
    if not jobs:
        return NO_HISTORY
    blocks = []
    for j in jobs:
        date = (j.get("created_at") or "").replace("T", " ").replace("Z", " UTC")
        blocks.append(
            f"🕒 {date} — {j.get('source_lang')} → {j.get('target_lang')} ({j.get('state')})\n"
            f"« {_clip(j.get('transcript') or '', 300)} »\n"
            f"« {_clip(j.get('translation') or '', 300)} »"
        )
    return "\n\n".join(blocks)


def stats(data: dict[str, Any]) -> str:
    names = {"stt": "STT", "translate": "Traduction", "tts": "TTS", "total": "Total"}
    lines = [f"📊 Sur {data['jobs_sampled']} demandes récentes"]
    for key, label in names.items():
        st = data["stages"][key]
        if st["count"]:
            lines.append(
                f"{label} : médiane {seconds(st['median_ms'])}, p95 {seconds(st['p95_ms'])}"
            )
    lines.append(f"Caractères TTS ce mois : {data['tts_characters_month']}")
    lines.append(f"Caractères TTS au total : {data['tts_characters_total']}")
    return "\n".join(lines)
