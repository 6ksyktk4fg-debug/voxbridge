"""Claviers inline (libellés FR)."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from ..constants import LANGUAGES, SPEED_CHOICES, lang_flag

PAGE_SIZE = 8

BTN_GENERATE = "🔊 Générer l'audio"
BTN_EDIT = "✏️ Corriger le texte"
BTN_LANG = "🌐 Changer la langue"
BTN_CANCEL = "❌ Annuler"
BTN_CLONE = "✅ Créer ma voix"
BTN_CLONE_CANCEL = "❌ Annuler le clonage"
BTN_CLONE_REPLACE = "⚠️ Oui, remplacer ma voix"
SPEED_BUTTON_LABELS = {0.85: "lent", 0.92: "défaut", 1.0: "normal", 1.08: "rapide"}
BTN_PREV = "◀️"
BTN_NEXT = "▶️"
BTN_AUTO = "🔎 Détection auto"


def job_keyboard(job_id: str, voice: str = "own") -> InlineKeyboardMarkup:
    v = "o" if voice == "own" else "n"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=BTN_GENERATE, callback_data=f"gen:{v}:{job_id}"),
                InlineKeyboardButton(text=BTN_EDIT, callback_data=f"edit:{v}:{job_id}"),
            ],
            [
                InlineKeyboardButton(text=BTN_LANG, callback_data=f"jlang:{v}:{job_id}"),
                InlineKeyboardButton(text=BTN_CANCEL, callback_data=f"cancel:{v}:{job_id}"),
            ],
        ]
    )


def language_keyboard(
    prefix: str, page: int = 0, include_auto: bool = False
) -> InlineKeyboardMarkup:
    """2 colonnes, pagination au-delà de 8 langues. callback = f"{prefix}:{code}"."""
    codes = list(LANGUAGES)
    pages = max(1, (len(codes) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    chunk = codes[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    rows: list[list[InlineKeyboardButton]] = []
    if include_auto and page == 0:
        rows.append([InlineKeyboardButton(text=BTN_AUTO, callback_data=f"{prefix}:auto")])
    for i in range(0, len(chunk), 2):
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{lang_flag(c)} {LANGUAGES[c]['label']}", callback_data=f"{prefix}:{c}"
                )
                for c in chunk[i : i + 2]
            ]
        )
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text=BTN_PREV, callback_data=f"pg:{prefix}:{page - 1}"))
        if page < pages - 1:
            nav.append(InlineKeyboardButton(text=BTN_NEXT, callback_data=f"pg:{prefix}:{page + 1}"))
        rows.append(nav)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def clone_keyboard(ready: bool) -> InlineKeyboardMarkup:
    rows = []
    if ready:
        rows.append([InlineKeyboardButton(text=BTN_CLONE, callback_data="clone:go")])
    rows.append([InlineKeyboardButton(text=BTN_CLONE_CANCEL, callback_data="clone:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def clone_confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=BTN_CLONE_REPLACE, callback_data="clone:replace")],
            [InlineKeyboardButton(text=BTN_CLONE_CANCEL, callback_data="clone:cancel")],
        ]
    )


def speed_keyboard(current: float) -> InlineKeyboardMarkup:
    buttons = []
    for value in SPEED_CHOICES:
        mark = "● " if abs(value - current) < 1e-3 else ""
        label = f"{mark}{value:.2f}".replace(".", ",") + f" · {SPEED_BUTTON_LABELS[value]}"
        buttons.append(InlineKeyboardButton(text=label, callback_data=f"sp:{value}"))
    return InlineKeyboardMarkup(inline_keyboard=[buttons[:2], buttons[2:]])


def anon_keyboard(rooms: list[dict[str, str]], max_items: int = 20) -> InlineKeyboardMarkup:
    """Boutons : une conversation Signal par ligne (index dans la session).

    20 lignes : avec deux numéros pontés, les contacts Signal ne doivent pas être coupés
    par la limite quand les portails WhatsApp occupent la fin de la liste.
    """
    rows = [
        [InlineKeyboardButton(text=f"🎭 {r['name'][:32]}", callback_data=f"anr:{i}")]
        for i, r in enumerate(rooms[:max_items])
    ]
    rows.append([InlineKeyboardButton(text="❌ Annuler", callback_data="anx")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def wa_keyboard(rooms: list[dict[str, str]], max_items: int = 10) -> InlineKeyboardMarkup:
    """Boutons : une conversation WhatsApp par ligne (route clavier /waq)."""
    rows = [
        [InlineKeyboardButton(text=f"💬 {r['name'][:32]}", callback_data=f"war:{i}")]
        for i, r in enumerate(rooms[:max_items])
    ]
    rows.append([InlineKeyboardButton(text="❌ Annuler", callback_data="wax")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def main_keyboard() -> InlineKeyboardMarkup:
    """Accès direct aux actions principales (bouton d'anonymisation)."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🎭 Anonymiser un vocal", callback_data="anon01")],
        ]
    )
