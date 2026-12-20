"""Notes vocales anonymisées vers Signal via le pont mautrix-signal.

Rôle : prendre un texte (transcription d'un vocal), le synthétiser avec une **voix
étrangère** (jamais le clone du propriétaire), convertir en OGG/Opus et le déposer dans
le salon Matrix ponté vers la conversation Signal visée. Le pont le remet à Signal comme
**vraie note vocale** (marquage MSC3245), envoyée depuis le compte de l'utilisateur.

Aucune dépendance au pipeline de traduction : on réutilise seulement les fournisseurs
STT/TTS déjà instanciés par VoxBridge.

Deux pièges du pont sont traités ici :
- une conversation Signal n'est reconnaissable que par la présence d'un **ghost**
  `@signal_…` dans ses membres (les espaces et le salon de gestion n'en ont pas) ;
- le pont **invite** le compte Matrix dans les nouveaux salons sans qu'il les rejoigne :
  on accepte l'invitation avant d'envoyer, sinon Matrix répond 403.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from . import audio as audio_tools

log = logging.getLogger(__name__)

VOICE_FILENAME = "note-vocale.ogg"
# Fils techniques à ne jamais proposer comme destinataire
EXCLUDED_LABELS = ("status broadcast", "broadcast")
# Les deux ponts : mautrix-signal (@signal_…) et mautrix-whatsapp (@whatsapp_…).
# Une vraie conversation distante contient au moins un de ces « ghosts ».
GHOST_PREFIXES = ("@signal_", "@whatsapp_")


class SignalAnonError(Exception):
    """Erreur d'envoi vers Signal (réseau, média, permission)."""


class SignalAnon:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        homeserver: str,
        token: str,
        tts: Any,
        stt: Any,
        voice_id: str,
        tts_model: str = "eleven_v4",
        language: str = "fr",
        wa_whitelist: tuple[str, ...] = (),
        own_voice_id: str = "",
        account_labels: dict[str, str] | None = None,
    ) -> None:
        self.client = client
        self.hs = (homeserver or "").rstrip("/")
        self.token = token or ""
        self.tts = tts
        self.stt = stt
        self.voice_id = voice_id or ""
        self.tts_model = tts_model
        self.language = language
        # WhatsApp : n'exposer que les conversations listées ici (vide = toutes).
        self.wa_whitelist = tuple(w.casefold() for w in wa_whitelist if w.strip())
        # Voix du propriétaire : sert à la route clavier /waq (espagnol avec SA voix).
        # Le clone n'est jamais utilisé pour /anon (voix étrangère).
        self.own_voice_id = own_voice_id or ""
        # Libellés des comptes du pont, indexés par ACI (`@signal_<aci>` → « compte 2 »).
        # Plusieurs comptes Signal peuvent coexister sur le même pont : sans suffixe,
        # le même contact apparaît deux fois avec le même nom et l'utilisateur ne sait
        # pas quel compte enverra. Les ACI sont lus dans les logs du pont (`list-logins`).
        self.account_labels = {
            (k or "").strip().lower(): v.strip()
            for k, v in (account_labels or {}).items()
            if (k or "").strip() and (v or "").strip()
        }

    # ------------------------------------------------------------------ infra
    @property
    def configured(self) -> bool:
        return bool(self.hs and self.token and self.voice_id)

    @property
    def _auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    async def _api(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        content: bytes | None = None,
        ctype: str | None = None,
        timeout: float = 30.0,
        quiet: tuple[int, ...] = (),
    ) -> Any:
        headers = dict(self._auth)
        if body is not None:
            headers["Content-Type"] = "application/json"
            content = json.dumps(body).encode()
        elif ctype:
            headers["Content-Type"] = ctype
        try:
            resp = await self.client.request(
                method, f"{self.hs}{path}", headers=headers, content=content, timeout=timeout
            )
        except httpx.HTTPError as exc:
            raise SignalAnonError("Signal : Matrix injoignable") from exc
        if resp.status_code in quiet:
            return {}
        if resp.status_code == 403:
            raise SignalAnonError(
                "Signal : le compte Matrix n'est pas membre de ce salon "
                "(invitation du pont non acceptée)"
            )
        if resp.status_code >= 400:
            log.warning(
                "Matrix %s %s -> HTTP %s : %s", method, path, resp.status_code, resp.text[:200]
            )
            raise SignalAnonError(f"Signal : Matrix a répondu {resp.status_code}")
        if not resp.content:
            return {}
        try:
            return resp.json()
        except ValueError:
            return resp.content

    async def ensure_joined(self, room_id: str) -> None:
        """Accepte l'invitation du pont si nécessaire (idempotent)."""
        try:
            await self._api("POST", f"/_matrix/client/v3/rooms/{quote(room_id)}/join", body={})
        except SignalAnonError:
            pass

    # --------------------------------------------------------------- contacts
    async def _label(self, room_id: str, members: dict[str, Any]) -> str:
        """Nom du salon ; à défaut, le nom d'affichage du contact distant (ghost)."""
        q = quote(room_id)
        name = (
            await self._api("GET", f"/_matrix/client/v3/rooms/{q}/state/m.room.name",
                            quiet=(403, 404))
        ).get("name", "") or ""
        if name:
            return name
        for mxid, info in members.items():
            if mxid.split(":")[0].startswith(GHOST_PREFIXES):
                label = (info or {}).get("display_name") or ""
                if label:
                    return label
        return "(sans nom)"

    async def _join_pending(self) -> int:
        """Rejoint les salons où un pont nous a invités.

        Les invitations arrivent souvent SANS `m.room.name` : on ne peut donc pas filtrer
        avant d'entrer. On rejoint, puis on lit le nom — sinon les nouvelles conversations
        n'apparaissent jamais dans la liste.
        """
        sync = await self._api("GET", "/_matrix/client/v3/sync?timeout=0", quiet=(400,))
        invites = (sync.get("rooms", {}) or {}).get("invite", {}) or {}
        joined = 0
        for rid, payload in invites.items():
            events = (payload or {}).get("invite_state", {}).get("events", [])
            # L'invitant est un compte des ponts : @signalbot, @whatsappbot, ou un ghost
            # @signal_…/@whatsapp_… — tester « signal »/« whatsapp » dans la partie locale
            # est le seul test qui couvre aussi les bots (attention : « @whatsappbot » ne
            # commence PAS par « @whatsapp_ »).
            from_bridge = any(
                ev.get("type") == "m.room.member"
                and any(
                    key in ev.get("sender", "").split(":")[0].lower()
                    for key in ("signal", "whatsapp")
                )
                for ev in events
            )
            if not from_bridge:
                continue
            try:
                await self._api("POST", f"/_matrix/client/v3/rooms/{quote(rid)}/join", body={})
                joined += 1
            except SignalAnonError:
                continue
        return joined

    def _account_label(self, ghost: str) -> str:
        """Libellé du compte Signal qui porte `ghost` ('' si ACI non déclaré)."""
        aci = ghost.split(":")[0].removeprefix("@signal_").lower()
        for key, label in self.account_labels.items():
            if aci == key or aci.startswith(key):
                return label
        return ""

    def _own_logins(self, entries: list[dict[str, Any]]) -> dict[str, str]:
        """Ghost du compte -> libellé, déduit des salons « note to self ».

        Un salon « Signal Note to Self » ne contient QUE le ghost du compte qui l'a créé
        (plus le bot) : c'est la seule marque non ambiguë de l'identité émettrice.
        """
        own: dict[str, str] = {}
        for e in entries:
            ghosts = e["ghosts"]
            if len(ghosts) == 1 and "note to self" in e["name"].casefold():
                own[ghosts[0]] = self._account_label(ghosts[0])
        return own

    async def rooms(self, max_items: int = 20, network: str = "all") -> list[dict[str, str]]:
        """Conversations distantes prêtes à recevoir un vocal.

        Une conversation distante = salon contenant au moins un ghost `@signal_…` ou
        `@whatsapp_…`. Les invitations en attente sont acceptées à la volée.

        `network` : "all" (défaut, comportement historique de /anon), "whatsapp" ou
        "signal". Pour un réseau demandé explicitement, le filtre `wa_whitelist` est
        ignoré : il ne sert qu'à restreindre l'affichage mixte de /anon, pas à masquer
        le réseau que la route clavier cible.

        Le pont peut porter plusieurs numéros : chaque portail est rattaché au login qui
        l'a créé (`portal.receiver` côté pont), donc l'envoi part du bon numéro. On ajoute
        le libellé du compte au nom (« Saas · compte 2 ») pour que le choix soit explicite
        quand un contact existe sur plusieurs comptes.
        """
        wanted = (network or "all").strip().lower()
        if wanted == "whatsapp":
            prefixes: tuple[str, ...] = ("@whatsapp_",)
        elif wanted == "signal":
            prefixes = ("@signal_",)
        else:
            wanted, prefixes = "all", GHOST_PREFIXES
        await self._join_pending()
        data = await self._api("GET", "/_matrix/client/v3/joined_rooms")
        joined = data.get("joined_rooms", []) if isinstance(data, dict) else []
        entries: list[dict[str, Any]] = []
        for rid in joined:
            q = quote(rid)
            members = (
                await self._api("GET", f"/_matrix/client/v3/rooms/{q}/joined_members",
                                quiet=(403, 404))
            ).get("joined", {}) or {}
            ghosts = [m for m in members if m.split(":")[0].startswith(GHOST_PREFIXES)]
            if not ghosts:
                continue  # espace, salon de gestion, DM Matrix : pas une conversation distante
            entries.append(
                {"room_id": rid, "name": await self._label(rid, members), "ghosts": ghosts}
            )
        own = self._own_logins(entries)
        counts = Counter(g for e in entries for g in e["ghosts"])
        out: list[dict[str, str]] = []
        for e in entries:
            ghosts = e["ghosts"]
            label = e["name"]
            if not any(g.split(":")[0].startswith(prefixes) for g in ghosts):
                continue
            if any(x in label.casefold() for x in EXCLUDED_LABELS):
                continue  # fils techniques (statuts WhatsApp…)
            is_whatsapp = any(
                m.split(":")[0].startswith("@whatsapp_") for m in ghosts
            )
            if (
                wanted == "all"
                and is_whatsapp
                and self.wa_whitelist
                and not any(w in label.casefold() for w in self.wa_whitelist)
            ):
                continue  # WhatsApp non listé : inutile dans le choix du destinataire
            owner = next((g for g in ghosts if self._account_label(g)), None)
            if owner is None:
                owner = next((g for g in ghosts if g in own), None)
            if owner is None and len(ghosts) > 1:
                # Repli : le ghost présent dans le plus de portails est celui du compte.
                ranked = sorted(ghosts, key=lambda g: counts[g], reverse=True)
                if counts[ranked[0]] > counts[ranked[1]]:
                    owner = ranked[0]
            via = (self._account_label(owner) if owner else "") or (
                own.get(owner, "") if owner else ""
            )
            out.append(
                {
                    "room_id": e["room_id"],
                    "name": f"{label} · {via}" if via else label,
                    "_wa": is_whatsapp,
                }
            )
        # Signal d'abord : un pont peut porter plusieurs numéros et l'utilisateur vient
        # chercher un contact Signal ; WhatsApp a sa propre route clavier (/waq).
        out.sort(key=lambda r: (r["_wa"], r["name"].casefold()))
        return [
            {"room_id": r["room_id"], "name": r["name"]} for r in out[:max_items]
        ]

    # ------------------------------------------------------------------ audio
    async def transcribe(self, path: Path) -> str:
        if self.stt is None:
            raise SignalAnonError("Signal : STT non configuré")
        res = await self.stt.transcribe(path, self.language)
        text = (getattr(res, "text", "") or "").strip()
        if not text:
            raise SignalAnonError("Signal : transcription vide")
        return text

    async def anonymized_voice(
        self,
        text: str,
        workdir: Path,
        *,
        voice_id: str | None = None,
        language: str | None = None,
        tempo: float | None = None,
    ) -> tuple[Path, float]:
        """Texte -> OGG/Opus mono.

        Sans argument : voix étrangère, comportement historique de /anon.
        `voice_id`/`language` permettent la **voix du propriétaire** dans la langue
        cible (route clavier /waq : espagnol dominicain avec sa voix). `tempo` applique
        le même `atempo` que le pipeline (TTS_SPEED_MODE=post), sinon la voix ne sonne
        pas comme dans le bot.
        """
        if self.tts is None:
            raise SignalAnonError("Signal : TTS non configuré")
        workdir.mkdir(parents=True, exist_ok=True)
        res = await self.tts.synthesize(
            text, voice_id or self.voice_id, self.tts_model, language or self.language
        )
        mp3 = workdir / "anon.mp3"
        mp3.write_bytes(res.audio)
        source = mp3
        if tempo and abs(float(tempo) - 1.0) > 1e-3:
            slowed = workdir / "anon-tempo.mp3"
            await audio_tools.change_tempo(mp3, slowed, float(tempo))
            source = slowed
        ogg = workdir / VOICE_FILENAME
        await audio_tools.to_opus(source, ogg)
        duration = await audio_tools.probe_duration(ogg)
        return ogg, duration

    async def send_voice(
        self, room_id: str, ogg: Path, duration_s: float, caption: str = ""
    ) -> str:
        """Upload + événement m.audio marqué note vocale. Retourne l'event_id."""
        blob = ogg.read_bytes()
        upload = await self._api(
            "POST",
            f"/_matrix/media/v3/upload?filename={quote(VOICE_FILENAME)}",
            content=blob,
            ctype="audio/ogg",
            timeout=90.0,
        )
        mxc = (upload or {}).get("content_uri")
        if not mxc:
            raise SignalAnonError("Signal : upload média refusé")
        ms = int(duration_s * 1000)
        content = {
            "msgtype": "m.audio",
            "body": VOICE_FILENAME,
            "filename": VOICE_FILENAME,
            "url": mxc,
            # La taille réelle est OBLIGATOIRE : size=0 fait échouer l'upload côté Signal (HTTP 400)
            "info": {"mimetype": "audio/ogg", "size": len(blob), "duration": ms},
            # Marquage « note vocale » (MSC3245 + MSC1767), sinon le destinataire voit un fichier
            "org.matrix.msc3245.voice": {},
            "org.matrix.msc1767.audio": {"duration": ms},
            "org.matrix.msc1767.file": {
                "url": mxc,
                "mimetype": "audio/ogg",
                "size": len(blob),
                "name": VOICE_FILENAME,
            },
            "org.matrix.msc1767.text": caption or "",
        }
        path = (
            f"/_matrix/client/v3/rooms/{quote(room_id)}"
            f"/send/m.room.message/anon-{ms}-{len(blob)}"
        )
        try:
            sent = await self._api("PUT", path, body=content)
        except SignalAnonError as exc:
            if "pas membre" not in str(exc):
                raise
            await self.ensure_joined(room_id)  # invitation du pont non acceptée
            sent = await self._api("PUT", path, body=content)
        return (sent or {}).get("event_id", "")
