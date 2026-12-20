# VoxBridge AI

Traducteur vocal personnel : un vocal (ou un texte) entre, il est transcrit, traduit, puis
relu **avec la voix clonée de son propriétaire** (ElevenLabs). Deux interfaces, un seul
backend FastAPI : un bot Telegram (long polling) et une PWA servie sur `/`.

## Fonctionnalités

- Traduction de vocaux et de textes, dans les deux sens (détection automatique).
- Synthèse avec la **voix clonée** du propriétaire, ou une voix neutre pour les vocaux entrants.
- Bot Telegram : `/start` `/langue` `/source` `/mode` `/voix` `/vitesse` `/cloner`
  `/credits` `/conversation` (`/conversation reset`) `/dernier` `/historique` `/stats` `/aide`.
- Mode **vérification** (défaut) : transcription + traduction affichées, l'audio n'est
  généré qu'après `🔊 Générer l'audio` (aucun crédit ElevenLabs consommé sinon).
  Mode **express** : vocal traduit directement.
- PWA (manifest + service worker) pour l'usage mobile.
- Clonage de voix guidé depuis Telegram (`/cloner`) ou via l'API admin.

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
cp .env.example .env && export $(grep -v '^#' .env | xargs)   # optionnel
DATA_DIR=./data python -m app.main      # http://localhost:8080
```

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

### Clonage de la voix

`/cloner` dans Telegram : 1 à 3 vocaux, 60–180 s au total (compteur mesuré par FFprobe),
puis `✅ Créer ma voix`, avec confirmation explicite si un clone actif existe (un slot est
consommé). Le `voice_id` est stocké en base (`voice_profiles`) et utilisé à chaud ;
`ELEVEN_VOICE_ID_OWN` ne sert que de valeur initiale. Échantillons supprimés dès le succès.
Équivalent HTTP : `POST /admin/voices/clone` (multipart `name` + `files[]`, plus
`replace=true` si un clone actif existe, sinon 409).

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
