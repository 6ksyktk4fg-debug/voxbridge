# VoxBridge AI

Traducteur vocal personnel : un vocal (ou un texte) entre, il est transcrit, traduit, puis
relu **avec la voix clonée de son propriétaire** (ElevenLabs). Deux interfaces, un seul
backend FastAPI : un bot Telegram (long polling) et une PWA servie sur `/`.

## À qui s'adresse ce projet

Projet personnel, **mono-utilisateur**, pensé pour quelqu'un qui échange des vocaux
dans plusieurs langues et veut les traduire avec sa propre voix. L'interface (bot
Telegram, messages, README) est **en français**. Le projet suppose des comptes
**payants** chez les fournisseurs d'API (ElevenLabs pour la voix clonée, OpenAI et/ou
DeepSeek pour la transcription/traduction) ; ce n'est pas une solution clé en main
ni gratuite.

## Fonctionnalités

- Traduction de vocaux et de textes, dans les deux sens (détection automatique).
- Synthèse avec la **voix clonée** du propriétaire, ou une voix neutre pour les vocaux entrants.
- Bot Telegram : `/start` `/langue` `/source` `/mode` `/voix` `/vitesse` `/cloner`
  `/credits` `/conversation` (`/conversation reset`) `/anon` `/dernier` `/historique`
  `/stats` `/aide`.
- Mode **vérification** (défaut) : transcription + traduction affichées, l'audio n'est
  généré qu'après `🔊 Générer l'audio` (aucun crédit ElevenLabs consommé sinon).
  Mode **express** : vocal traduit directement.
- PWA (manifest + service worker) pour l'usage mobile.
- Clonage de voix guidé depuis Telegram (`/cloner`) ou via l'API admin.
- Optionnel : ponts Matrix (mautrix-signal / mautrix-whatsapp) pour envoyer des notes
  vocales anonymisées vers Signal/WhatsApp (voir « Ponts Matrix » plus bas).

## Architecture

```
STT (OpenAI whisper-1 | ElevenLabs Scribe)
  → traduction (DeepSeek | OpenAI gpt-4o-mini)
  → TTS ElevenLabs (eleven_v4, repli eleven_multilingual_v2, option eleven_flash_v2_5)
  → MP3 + OGG/Opus (FFmpeg)
```

- FastAPI + bot aiogram 3 dans un seul processus : `python -m app.main`.
- Cœur : `app/pipeline.py` (STT → traduction → TTS, jobs SQLite, purge, clonage).
- Fournisseurs derrière des ABC (`app/providers/base.py`), choisis par `STT_PROVIDER` /
  `TRANSLATE_PROVIDER`. Aucun modèle local.
- Logique du bot dans `BotService` (`app/bot/handlers.py`), testable sans Telegram.
- Données dans `$DATA_DIR` (défaut `/data`) : base SQLite, `audio/`, `tmp/`, `clone/`.

Budget réaliste : 4 à 6 s pour un message de 5 s (STT + traduction + TTS). C'est un
traducteur de messages, pas un interprète temps réel.

## Prérequis

- Python 3.12+ et FFmpeg (usage local), **ou** Docker + Docker Compose.
- Clés API selon les fonctions voulues : Telegram, OpenAI et/ou DeepSeek, ElevenLabs.

L'application démarre sans aucune clé : les fonctions manquantes sont désactivées
proprement (`/api/config/status` dit lesquelles) et `/health` répond toujours 200.

## Installation (Docker Compose)

```bash
cp .env.example .env        # remplir les clés nécessaires
docker compose up -d --build
# API/PWA : http://127.0.0.1:8089
```

Sans Docker :

```bash
pip install -r requirements-dev.txt     # ffmpeg doit être installé
cp .env.example .env
set -a; . ./.env; set +a                # charge .env (robuste aux lignes vides)
DATA_DIR=./data python -m app.main      # http://localhost:8080
```

Deux remarques :

- **Ports.** Le conteneur écoute toujours sur 8080 en interne ; Docker Compose le
  publie sur `127.0.0.1:8089`, tandis qu'en local (sans Docker) l'application écoute
  directement sur `PORT` (8080 par défaut). C'est normal d'avoir deux numéros.
- **`DATA_DIR`.** Le défaut est `/data` (le chemin attendu dans le conteneur). En
  local, il faut donc passer `DATA_DIR=./data` (ou créer `/data`) : la base SQLite,
  `audio/`, `tmp/` et `clone/` y vivent.

Alternative : `scripts/deploy.sh` construit l'image si besoin et lance un conteneur
unique (données dans `./data`, secrets dans `.env`). Vérification :
`scripts/smoke_test.sh`.

## Configuration

Voir `.env.example` pour la liste complète. Secrets : `TELEGRAM_BOT_TOKEN`,
`OPENAI_API_KEY`, `DEEPSEEK_API_KEY`, `ELEVENLABS_API_KEY`, `WEB_ACCESS_TOKEN`,
`ADMIN_TOKEN`. Variables notables :

| Variable | Rôle | Défaut |
|---|---|---|
| `ALLOWED_TELEGRAM_IDS` | IDs Telegram autorisés (séparés par des virgules) | — |
| `STT_PROVIDER` / `TRANSLATE_PROVIDER` | Choix des fournisseurs | `openai` / `deepseek` |
| `ELEVEN_VOICE_ID_OWN` | Voix clonée initiale (remplaçable à chaud via la base) | — |
| `TTS_SPEED_MODE` / `TTS_SPEED` | Vitesse de prononciation (`post` = atempo FFmpeg) | `post` / `0.92` |
| `MAX_AUDIO_MB` / `MAX_AUDIO_SECONDS` | Limites d'entrée | 20 / 300 |
| `AUDIO_TTL_HOURS` | Purge des audios (au démarrage puis horaire) | 24 |
| `OWNER_LANGUAGE` / `AUTO_REVERSE` | Sens inverse automatique vers la langue du propriétaire | `fr` / `true` |
| `OPENAI_TRANSLATE_MODEL` / `ELEVEN_STT_MODEL` | Modèles alternatifs (OpenAI / ElevenLabs) | `gpt-4o-mini` / `scribe_v2` |
| `LINK_TOKEN` / `PUBLIC_BASE_URL` | Routes « clavier » (`/tr`, `/quick`, `/anonq`, `/waq`) et liens audio signés | — |
| `HTTP_TIMEOUT_S` | Timeout HTTP global des appels fournisseurs | 60 |
| `MATRIX_*` | Ponts Matrix / Signal / WhatsApp (voir section dédiée) | désactivé |

Les noms de modèles par défaut (`TRANSLATE_MODEL=deepseek-flash`,
`ELEVEN_TTS_MODEL=eleven_v4`, etc.) correspondent aux identifiants utilisés en
production en 2026 ; **vérifiez les identifiants de modèles disponibles chez votre
fournisseur** et ajustez si besoin. La langue cible par défaut est l'espagnol
dominicain (`es-DO`, prompt dédié dans `app/constants.py`) : changez
`DEFAULT_TARGET_LANG` pour une autre variante.

## Utilisation

### API

| Méthode | Route | Auth |
|---|---|---|
| GET | `/health`, `/api/config/status`, `/api/languages` | — |
| POST | `/api/translate` (multipart) | Bearer `WEB_ACCESS_TOKEN` |
| POST | `/api/synthesize` (JSON) | Bearer web |
| GET | `/api/audio/{id}`, `/api/history`, `/api/stats` | Bearer web |
| GET/POST | `/api/settings` | Bearer web |
| POST | `/admin/voices/clone`, `/admin/purge` | Bearer `ADMIN_TOKEN` |
| GET | `/admin/voices`, `/admin/models/tts` | Bearer admin |
| GET/POST | `/tr` (texte → traduction/audio, pensé pour un clavier) | `LINK_TOKEN` |
| GET | `/quick` (texte → traduction → audio en un appel) | Bearer web ou `LINK_TOKEN` |
| GET | `/anonq`, `/waq` (vocal anonymisé Signal / note vocale WhatsApp via pont Matrix) | `LINK_TOKEN` |
| GET | `/audio/{id}[/{fmt}]?sig=…` (lien audio signé, sans jeton dans l'URL) | signature `sig` |

> ⚠️ **Jeton dans l'URL.** Les routes protégées par `LINK_TOKEN` acceptent le jeton
> en paramètre de requête (`?token=…`) pour rester utilisables depuis un clavier ou
> un raccourci. Un jeton en query string peut apparaître dans les journaux des
> reverse proxies et dans l'historique du navigateur : préférez l'en-tête
> `Authorization: Bearer …` quand le client le permet. Le jeton du bot Telegram est
> interpolé dans les URL `api.telegram.org` ; les erreurs HTTP sont journalisées sans
> l'URL pour ne pas le divulguer.

### Clonage de la voix

`/cloner` dans Telegram : 1 à 3 vocaux, 60–180 s au total (compteur mesuré par FFprobe),
puis `✅ Créer ma voix`, avec confirmation explicite si un clone actif existe (un slot est
consommé). Le `voice_id` est stocké en base (`voice_profiles`) et utilisé à chaud ;
`ELEVEN_VOICE_ID_OWN` ne sert que de valeur initiale. Échantillons supprimés dès le succès.
Équivalent HTTP : `POST /admin/voices/clone` (multipart `name` + `files[]`, plus
`replace=true` si un clone actif existe, sinon 409).

### Clonage de voix : consentement et cadre légal

Ne clonez que **votre propre voix**, ou celle d'une personne qui vous a donné son
**consentement explicite**. Une voix est une donnée biométrique : selon votre
juridiction (en Europe, le **RGPD**), son traitement suppose une base légale, une
information de la personne et le respect de ses droits (retrait du consentement,
suppression). N'utilisez jamais une voix clonée pour usurper une identité ou tromper
un tiers ; les vocaux « anonymisés » (voix neutre) ne vous déchargent pas de vos
obligations légales.

### Ponts Matrix (optionnel)

Si `MATRIX_HS` et `MATRIX_TOKEN` sont renseignés (voir `.env.example`), VoxBridge peut
envoyer des **notes vocales** dans des conversations Signal ou WhatsApp via un
homeserver Matrix équipé de [mautrix-signal](https://docs.mau.fi/bridges/go/signal/)
et/ou [mautrix-whatsapp](https://docs.mau.fi/bridges/go/whatsapp/) :

- `/anon` dans Telegram : un vocal reçu est transcrit, synthétisé avec une **voix
  neutre** (jamais le clone du propriétaire) et déposé comme vraie note vocale dans
  la conversation choisie (boutons inline).
- `/anonq` et `/waq` (jeton `LINK_TOKEN`) : variantes HTTP pensées pour un clavier
  iOS / un raccourci — le texte saisi est traduit (`/waq`) ou anonymisé (`/anonq`),
  puis le choix du destinataire est poussé dans Telegram.
- `MATRIX_SIGNAL_VOICE_ID` choisit la voix des envois anonymisés (défaut :
  `ELEVEN_VOICE_ID_OTHER`) ; `MATRIX_ANON_WA_WHITELIST` restreint les conversations
  WhatsApp proposées ; `MATRIX_SIGNAL_ACCOUNT_LABELS` distingue les comptes si le
  pont en porte plusieurs.

Sans ces variables, tout fonctionne sauf ces trois commandes/routes, qui répondent
proprement « non configuré ».

## Tests

```bash
make test     # pytest -q  (hors ligne : tous les fournisseurs sont mockés)
make lint     # ruff check app tests scripts
```

## Limites et sécurité

- Conçu pour un usage **mono-utilisateur** (liste blanche Telegram + jetons Bearer).
- Aucun secret dans le dépôt ; tout passe par les variables d'environnement.
- Les audios sont purgés après `AUDIO_TTL_HOURS` ; les échantillons de clonage sont
  supprimés dès la création de la voix.
- Le port hôte par défaut n'écoute que sur `127.0.0.1` ; exposez derrière un reverse
  proxy TLS si besoin.
- Voir `SECURITY.md` pour signaler une vulnérabilité.

## Licence

MIT — voir `LICENSE` (Copyright (c) 2026 VDH).
