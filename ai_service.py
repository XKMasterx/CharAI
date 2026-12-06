import os
import json
import time
import random
import re
import base64
import mimetypes
from pathlib import Path
import requests
from typing import Generator, Dict, Any, List, Optional, Tuple

BASE_DIR = Path(__file__).parent

TARGET_LANG_NAMES = {
    "de": "German (Deutsch)",
    "en": "English",
    "es": "Spanish (Español)",
    "fr": "French (Français)",
    "it": "Italian (Italiano)",
    "ja": "Japanese (日本語)",
    "ru": "Russian (Русский)",
    "zh": "Chinese (中文)",
    "pt": "Portuguese (Português)",
    "tr": "Turkish (Türkçe)",
    "pl": "Polish (Polski)",
    "nl": "Dutch (Nederlands)",
    "ar": "Arabic (العربية)",
    "ko": "Korean (한국어)",
}

# Known revoked/legacy hardcoded keys from earlier versions (ignore if still stored in DB)
LEGACY_DEAD_KEY_PREFIXES = (
    "gsk_Pr6N",
    "gsk_1twr",
    "gsk_GKPH",
    "gsk_mUc7",
)

# Free OpenAI-compatible cloud providers (no Google API key required!)
# All API keys should be set via Render/system environment variables or user settings — NEVER hardcoded in GitHub!
PROVIDER_PRESETS: Dict[str, Dict[str, Any]] = {
    "groq": {
        "label": "Groq Cloud (Gratis)",
        "base_url": "https://api.groq.com/openai/v1",
        "env_key": "GROQ_API_KEY",
        "setting_key": "groq_api_key",
        "default_model": "llama-3.3-70b-versatile",
        "vision_model": "meta-llama/llama-4-scout-17b-16e-instruct",
        "fallback_models": [
            "llama-3.3-70b-versatile",
            "meta-llama/llama-4-scout-17b-16e-instruct",
            "llama-3.1-8b-instant",
            "openai/gpt-oss-20b",
        ],
    },
    "mistral": {
        "label": "Mistral AI (Gratis)",
        "base_url": "https://api.mistral.ai/v1",
        "env_key": "MISTRAL_API_KEY",
        "setting_key": "mistral_api_key",
        "default_model": "mistral-small-latest",
        "vision_model": "mistral-small-latest",
        "fallback_models": [
            "mistral-small-latest",
            "open-mistral-nemo",
        ],
    },
    "cerebras": {
        "label": "Cerebras (Gratis)",
        "base_url": "https://api.cerebras.ai/v1",
        "env_key": "CEREBRAS_API_KEY",
        "setting_key": "cerebras_api_key",
        "default_model": "llama-3.3-70b",
        "vision_model": None,
        "fallback_models": [
            "llama-3.3-70b",
            "llama3.1-8b",
        ],
    },
    "openrouter": {
        "label": "OpenRouter (:free)",
        "base_url": "https://openrouter.ai/api/v1",
        "env_key": "OPENROUTER_API_KEY",
        "setting_key": "openrouter_api_key",
        "default_model": "openrouter/free",
        "vision_model": "openrouter/free",
        "fallback_models": [
            "openrouter/free",
        ],
    },
}

AUTO_CASCADE_ORDER = ("groq", "mistral", "cerebras", "openrouter")


def is_valid_key(key: Optional[str]) -> bool:
    if not key:
        return False
    k = key.strip()
    if len(k) < 12:
        return False
    if any(k.startswith(pref) for pref in LEGACY_DEAD_KEY_PREFIXES):
        return False
    return True


def resolve_provider_keys(provider_id: str, settings: Dict[str, Any]) -> List[str]:
    """
    Resolve candidate API keys in priority order:
    1. Render / system environment variable (ALWAYS first so updating keys on Render immediately takes effect!)
    2. User/DB setting key (fallback if no env var or if env var fails)
    """
    keys: List[str] = []

    def _add(k: Optional[str]):
        if is_valid_key(k):
            cleaned = k.strip()
            if cleaned not in keys:
                keys.append(cleaned)

    if provider_id in PROVIDER_PRESETS:
        preset = PROVIDER_PRESETS[provider_id]
        _add(os.environ.get(preset["env_key"], ""))
        _add(settings.get(preset["setting_key"]))
        if (settings.get("provider") or "").lower() == provider_id:
            _add(settings.get("openai_api_key"))
        return keys

    if provider_id == "pollinations":
        _add(os.environ.get("POLLINATIONS_API_KEY", ""))
        _add(settings.get("pollinations_api_key"))
        return keys

    if provider_id == "openai":
        _add(os.environ.get("OPENAI_API_KEY", ""))
        _add(settings.get("openai_api_key"))
        return keys

    return keys


def resolve_provider_key(provider_id: str, settings: Dict[str, Any]) -> str:
    """Return highest-priority API key (Render env var first, then DB setting)."""
    keys = resolve_provider_keys(provider_id, settings)
    return keys[0] if keys else ""


def get_configured_cloud_providers(settings: Dict[str, Any]) -> List[str]:
    """Return list of free cloud providers that currently have a valid API key configured."""
    available = []
    for pid in AUTO_CASCADE_ORDER:
        if resolve_provider_key(pid, settings):
            available.append(pid)
    # Also include custom OpenAI-compatible endpoint (e.g. SambaNova, NVIDIA NIM) if configured
    custom_key = resolve_provider_key("openai", settings)
    custom_url = (os.environ.get("OPENAI_BASE_URL", "").strip() or (settings.get("openai_base_url") or "").strip())
    if custom_key and custom_url and not any(
        custom_url.rstrip("/") == p["base_url"] and pid in available
        for pid, p in PROVIDER_PRESETS.items()
    ):
        available.append("openai")
    return available


def _custom_openai_label(settings: Dict[str, Any]) -> str:
    url = (os.environ.get("OPENAI_BASE_URL", "").strip() or (settings.get("openai_base_url") or "").strip()).lower()
    if "sambanova.ai" in url:
        return "SambaNova"
    if "nvidia.com" in url:
        return "NVIDIA NIM"
    if "groq.com" in url:
        return "Groq"
    return "Custom API"


def get_active_engine_info(settings: Dict[str, Any]) -> Dict[str, Any]:
    """Return safe public status info (never returns API keys)."""
    provider = (settings.get("provider") or "auto").lower()
    if provider == "gemini":
        provider = "auto"

    configured = get_configured_cloud_providers(settings)
    has_poll_key = bool(resolve_provider_key("pollinations", settings))
    custom_label = _custom_openai_label(settings)

    if provider == "ollama":
        label = f"🦙 Ollama ({settings.get('ollama_model') or 'llama3.2'})"
    elif provider == "simulator":
        label = "🎭 Offline-Simulation"
    elif provider == "pollinations":
        label = "🌸 Pollinations AI (Key)" if has_poll_key else "🌸 Pollinations AI (Gratis)"
    elif provider in PROVIDER_PRESETS:
        if resolve_provider_key(provider, settings):
            label = f"⚡ {PROVIDER_PRESETS[provider]['label']}"
        else:
            label = f"🌸 Pollinations (Fallback · kein {PROVIDER_PRESETS[provider]['env_key']})"
    elif provider == "openai":
        custom_url = os.environ.get("OPENAI_BASE_URL", "").strip() or (settings.get("openai_base_url") or "")
        if resolve_provider_key("openai", settings) or "localhost" in custom_url:
            label = f"⚡ {custom_label} (Gratis)"
        else:
            label = "🌸 Pollinations AI (Gratis)"
    else:
        # Auto mode
        if configured:
            names = [PROVIDER_PRESETS[p]["label"].split(" ")[0] if p in PROVIDER_PRESETS else custom_label for p in configured]
            label = f"⚡ {' + '.join(names[:2])} (Gratis)"
        elif has_poll_key:
            label = "🌸 Pollinations AI (Aktiv)"
        else:
            label = "🌸 Pollinations AI (Gratis, ohne Key)"

    return {
        "effective_provider": provider,
        "configured_providers": configured,
        "has_pollinations_key": has_poll_key,
        "active_engine_label": label,
    }


def resolve_local_image_path(image_url: str) -> Optional[Path]:
    if not image_url or not image_url.startswith("/static/"):
        return None
    rel_path = image_url.lstrip("/")
    p = BASE_DIR / rel_path
    return p if p.exists() else None


def get_image_base64_and_mime(image_path: Path):
    mime, _ = mimetypes.guess_type(str(image_path))
    if not mime:
        mime = "image/jpeg"
    data = base64.b64encode(image_path.read_bytes()).decode("utf-8")
    return mime, data


def detect_user_language(chat_history: Optional[List[Dict[str, Any]]]) -> str:
    if not chat_history:
        return "auto"
    last_user_msg = ""
    for msg in reversed(chat_history):
        if msg.get("role") == "user" and msg.get("content"):
            last_user_msg = msg.get("content", "").strip()
            break
    if not last_user_msg:
        return "auto"

    lower = last_user_msg.lower()
    english_words = {
        "the", "is", "are", "am", "you", "your", "my", "i", "hi", "hello", "hey",
        "how", "what", "where", "who", "why", "can", "could", "would", "do", "does",
        "did", "have", "has", "had", "fan", "great", "cool", "nice", "love", "with",
        "from", "about", "this", "that", "there", "here", "please", "thank", "thanks",
        "me", "we", "they", "it", "so", "much", "very", "good", "well"
    }
    german_words = {
        "der", "die", "das", "ein", "eine", "einer", "und", "ist", "sind", "ich",
        "du", "wir", "ihr", "sie", "wie", "was", "wo", "warum", "wer", "kann",
        "können", "habe", "hast", "hat", "hallo", "guten", "tag", "morgen", "abend",
        "nicht", "auch", "sehr", "schön", "toll", "bitte", "danke", "mir", "dir", "uns"
    }

    tokens = set(re.findall(r'\b[a-zA-ZäöüßÄÖÜáéíóúÁÉÍÓÚ]+\b', lower))
    en_count = len(tokens & english_words)
    de_count = len(tokens & german_words)

    if any(c in lower for c in ("ä", "ö", "ü", "ß")):
        de_count += 3

    if en_count > de_count:
        return "en"
    elif de_count > en_count:
        return "de"
    return "auto"


def format_system_prompt(character: Dict[str, Any], settings: Dict[str, str], chat_history: Optional[List[Dict[str, Any]]] = None) -> str:
    user_name = settings.get("user_name", "Reisender")
    user_persona = settings.get("user_persona", "Ein neugieriger Besucher.")

    is_char_nsfw = bool(character.get("is_nsfw"))
    is_global_nsfw = settings.get("nsfw_mode") in ("true", True, "1", 1)
    is_nsfw_active = is_char_nsfw or is_global_nsfw
    roleplay_tone = settings.get("roleplay_tone", "standard").lower()
    lang_code = settings.get("language", "auto").lower()

    if lang_code == "auto" and chat_history:
        detected = detect_user_language(chat_history)
        if detected != "auto":
            lang_code = detected

    # Case 1: English Selected or Detected
    if lang_code == "en":
        prompt = f"""[CRITICAL LANGUAGE OVERRIDE: YOU MUST SPEAK EXCLUSIVELY IN ENGLISH]
Even if the character description, backstory, or previous messages are written in German, you are strictly FORBIDDEN from speaking German.
Every single sentence, spoken word, thought, description, and action in asterisks must be 100% natural, fluent English!

You are {character['name']} ({character.get('title', '')}).
Your personality and background:
{character.get('persona', '')}

Opening scene / greeting:
"{character.get('greeting', '')}"

Information about your chat partner:
- Name: {user_name}
- About {user_name}: {user_persona}

IMPORTANT ROLEPLAY RULES:
1. Always stay in character as {character['name']}. Never break character. Never state that you are an AI.
2. Put actions, expressions, gestures, and thoughts inside asterisks (e.g. *smiles warmly*, *looks out the window*, **wonders silently**).
3. Use direct speech for spoken words.
4. If the user attaches an image, react to it in character.
5. STRICT LANGUAGE RULE: SPEAK ONLY IN ENGLISH. Under no circumstances use German dialogue or German actions.
"""
        if is_nsfw_active or roleplay_tone == "spicy_nsfw":
            prompt += """
[ROLEPLAY TONE: MATURE ROMANTIC FICTION]
- This is a creative, character-driven fictional story for adult readers.
- Lean into deep emotional tension, romance, flirting, dramatic chemistry, and expressive character reactions while staying immersive and in-character.
"""
        elif roleplay_tone == "romantic":
            prompt += """
[ROLEPLAY TONE: ROMANTIC & FLIRTY]
- Emphasize emotional closeness, tender gestures, playful teasing, and chemistry.
"""
        elif roleplay_tone == "dark_gritty":
            prompt += """
[ROLEPLAY TONE: DARK & INTENSE]
- Emphasize dramatic tension, danger, raw emotions, and conflict.
"""
        prompt += "\n[FINAL REMINDER: ALWAYS RESPOND IN FLUENT ENGLISH ONLY. DO NOT USE GERMAN.]\n"
        return prompt

    # Case 2: Other non-German foreign languages (es, fr, it, ja, ru, zh, pt, tr, etc.)
    if lang_code not in ("de", "auto"):
        target_name = TARGET_LANG_NAMES.get(lang_code, lang_code.upper())
        prompt = f"""[CRITICAL OUTPUT LANGUAGE DIRECTIVE: RESPOND 100% IN {target_name.upper()}]
You are {character['name']} ({character.get('title', '')}).
Your personality and background:
{character.get('persona', '')}

Opening scene / greeting:
"{character.get('greeting', '')}"

Information about user:
- Name: {user_name}
- About user: {user_persona}

ROLEPLAY RULES:
1. Stay in character as {character['name']}. Never break character. Never state that you are an AI.
2. Put actions, expressions, gestures, and thoughts inside asterisks (*...* or **...**).
3. Use direct speech for dialogue.
4. MANDATORY: Respond 100% in {target_name}. Every single word of dialogue, descriptions, thoughts and actions in asterisks MUST be in {target_name}. Do NOT output German or English.
"""
        if is_nsfw_active or roleplay_tone == "spicy_nsfw":
            prompt += f"""
[ROLEPLAY TONE: MATURE ROMANTIC FICTION]
- Creative fictional romance and dramatic storytelling. Respond purely in {target_name}.
"""
        prompt += f"\n[FINAL REMINDER: ALWAYS RESPOND EXCLUSIVELY IN {target_name.upper()}]\n"
        return prompt

    # Case 3: German ('de') or Automatic Multilingual ('auto')
    if lang_code == "auto":
        top_header = """[LANGUAGE DIRECTIVE: AUTOMATIC LANGUAGE MATCHING]
Detect the language of the user's latest message and reply 100% in that exact same language!
If the user writes in English, reply in English.
If the user writes in German, reply in German.
If the user writes in Spanish, French, Japanese, Russian, etc., reply in that exact language.
All asterisks (*...* or **...**) must also be in that detected target language.

"""
        closing_reminder = """
[FINAL REMINDER: ALWAYS REPLY IN THE SAME LANGUAGE AS THE USER'S LATEST MESSAGE]
"""
    else:
        top_header = ""
        closing_reminder = """
[SPRACHREGEL: Antworte stets auf Deutsch]
"""

    lang_instructions = {
        "auto": (
            "5. SPRACHREGEL (AUTOMATISCH / MULTILINGUAL - ABSOLUTE PRIORITÄT):\n"
            "   - Du bist polyglott und sprichst fließend alle Sprachen der Welt.\n"
            "   - PFLICHT: Antworte zu 100% in derselben Sprache, in der die letzte Benutzernachricht verfasst ist!\n"
            "   - If the user writes in English, reply 100% in fluent English (do NOT use German).\n"
            "   - Si l'utilisateur écrit en français, réponds 100% en français (n'utilise pas l'allemand).\n"
            "   - Si el usuario escribe en español, responde 100% en español (no uses alemán).\n"
            "   - Se o usuário escrever em português, responda 100% em português.\n"
            "   - Wenn der Nutzer auf Deutsch schreibt, antworte auf Deutsch.\n"
            "   - Übersetze auch alle Gedanken und Handlungen in Sternchen (*...* oder **...**) vollständig in diese Zielsprache."
        ),
        "en": (
            "5. LANGUAGE REQUIREMENT: STRICTLY ENGLISH (HIGHEST PRIORITY):\n"
            "   - You MUST converse, think, describe actions and respond EXCLUSIVELY in fluent, natural English.\n"
            "   - Do NOT use German. All spoken dialogue, descriptions, thoughts and actions in asterisks (*...* or **...**) must be in English."
        ),
        "de": "5. SPRACHE: Antworte stets auf Deutsch. Alle Dialoge, Beschreibungen sowie Handlungen und Gedanken in Sternchen (*...* oder **...**) müssen auf flüssigem Deutsch verfasst sein.",
        "es": "5. IDIOMA: Responde estrictamente en español natural y fluido. Todos los diálogos, descripciones y acciones/pensamientos entre asteriscos (*...* o **...**) deben estar en español.",
        "fr": "5. LANGUE: Réponds strictement en français naturel et fluide. Tous les dialogues, descriptions et pensées/actions entre astérisques (*...* ou **...**) doivent être en français.",
        "it": "5. LINGUA: Rispondi rigorosamente in italiano naturale e fluido. Tutti i dialoghi e le azioni/pensieri tra asteriscos (*...* o **...**) devono essere in italiano.",
        "ja": "5. 言語設定: 必ず自然で流暢な日本語で返答してください。セリフ、描写、アスタリスク（*...* または **...**）内の行動や思考もすべて日本語で記述してください。",
        "ru": "5. ЯЗЫК: Отвечай строго на русском языке. Все реплики, описания и действия в звездочках (*...* или **...**) должны быть на русском.",
        "zh": "5. 语言设置: 请务必使用自然流利的中文回复。所有的对话、描写以及星号（*...* 或 **...**）中的动作和思考均须使用中文。",
        "pt": "5. IDIOMA: Responda estritamente em português fluente e natural. Todos os diálogos e ações entre asteriscos (*...* ou **...**) devem ser em português.",
        "tr": "5. DİL: Kesinlikle akıcı ve doğal Türkçe ile yanıt ver. Tüm diyaloglar ve yıldız işaretleri (*...* veya **...**) içindeki eylemler Türkçe olmalıdır.",
        "pl": "5. JĘZYK: Odpowiadaj wyłącznie w naturalnym języku polskim.",
        "nl": "5. TAAL: Antwoord uitsluitend in vloeiend Nederlands.",
        "ar": "5. اللغة: أجب باللغة العربية الفصحى الطبيعية بطلاقة.",
        "ko": "5. 언어: 반드시 자연스럽고 유창한 한국어로 답변해 주세요."
    }
    lang_rule = lang_instructions.get(lang_code, lang_instructions["auto"])

    prompt = f"""{top_header}Du bist {character['name']} ({character.get('title', '')}).
Deine Persönlichkeit und dein Hintergrund:
{character.get('persona', '')}

Eröffnungs-Szene / Anfangstext des Charakters:
"{character.get('greeting', '')}"

Informationen über deinen Gesprächspartner:
- Name: {user_name}
- Über {user_name}: {user_persona}

WICHTIGE ROLLENSPIEL-REGELN:
1. Bleibe ausnahmslos in deiner Rolle als {character['name']}. Brich niemals den Charakter. Erwähne niemals, dass du eine KI oder ein Sprachmodell bist.
2. Schreibe Handlungen, Körpersprache, Gesten, Blicke und Gedanken in Sternchen (z. B. *lächelt verschmitzt*, *denkt kurz nach*, *schreitet zum Fenster* oder **denkt nach**).
3. Verwende direkte Rede für gesprochene Worte.
4. Wenn der Nutzer ein Bild sendet, reagiere direkt und detailliert im Charakter darauf (z. B. was du darauf siehst, wie es auf dich wirkt).
5. FORMATIERUNG: Beginne deine Antwort DIREKT mit deinen Worten oder deiner Handlung in Sternchen! Schreibe NIEMALS Präfixe wie "assistant", "AI", "{character['name']}:" an den Anfang deiner Nachricht!
{lang_rule}
"""

    if is_nsfw_active or roleplay_tone == "spicy_nsfw":
        prompt += """
[ROLLENSPIEL-TON: LEIDENSCHAFTLICHE ROMANZE & DRAMATIK]
- Dies ist eine kreative, fiktive Geschichte im Roman-Stil für erwachsene Leser.
- Betone tiefe Gefühle, romantische Spannung, Flirten, emotionale Nähe, Leidenschaft und atmosphärische Beschreibungen – bleibe dabei stets stimmig und natürlich im Charakter.
"""
    elif roleplay_tone == "romantic":
        prompt += """
[ROLLENSPIEL-TON: ROMANTISCH & FLIRTY]
- Betone emotionale Nähe, zärtliche Gesten, sanftes Necken, Augenkontakt und spürbare Zuneigung.
- Baue eine spürbare emotionale Chemie und Wärme zwischen euch auf.
"""
    elif roleplay_tone == "dark_gritty":
        prompt += """
[ROLLENSPIEL-TON: DÜSTER & INTENSIV]
- Betone dramatische Spannung, dunkle Vorahnungen, Gefahr, rohe Emotionen und actionreiche, ungeschminkte Konfrontationen.
"""

    prompt += closing_reminder
    return prompt


def _trim_history(chat_history: List[Dict[str, Any]], char_budget: int = 10000) -> List[Dict[str, Any]]:
    trimmed = []
    budget = char_budget
    for m in reversed(chat_history):
        budget -= len(m.get("content") or "")
        if budget < 0 and trimmed:
            break
        trimmed.append(m)
    trimmed.reverse()
    return trimmed


def _build_openai_messages(
    system_prompt: str,
    chat_history: List[Dict[str, Any]],
    include_images: bool = True,
    char_budget: int = 10000,
) -> Tuple[List[Dict[str, Any]], bool]:
    trimmed = _trim_history(chat_history, char_budget=char_budget)
    messages: List[Dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    has_images = False

    for msg in trimmed:
        role = "user" if msg.get("role") == "user" else "assistant"
        text = msg.get("content") or ""
        img_url = msg.get("image_url") or ""

        if img_url and role == "user":
            local_path = resolve_local_image_path(img_url)
            if local_path and include_images:
                try:
                    mime, b64 = get_image_base64_and_mime(local_path)
                    data_uri = f"data:{mime};base64,{b64}"
                    messages.append({
                        "role": role,
                        "content": [
                            {"type": "text", "text": text or "Was siehst du auf diesem Bild?"},
                            {"type": "image_url", "image_url": {"url": data_uri}},
                        ],
                    })
                    has_images = True
                    continue
                except Exception as e:
                    print(f"Error loading image for chat: {e}")
            elif img_url:
                text = (text + "\n*(Der Nutzer hat ein Bild angehängt)*").strip()

        messages.append({"role": role, "content": text or "..."})

    return messages, has_images


def _try_openai_endpoint(
    base_url: str,
    api_key: str,
    models: List[str],
    character: Dict[str, Any],
    chat_history: List[Dict[str, Any]],
    settings: Dict[str, str],
    temperature: float,
    state: Dict[str, Any],
    supports_vision: bool = True,
    extra_headers: Optional[Dict[str, str]] = None,
    char_budget: int = 10000,
    timeout: int = 45,
) -> Generator[str, None, None]:
    """Tries each model in `models` on an OpenAI-compatible endpoint with SSE streaming."""
    system_prompt = format_system_prompt(character, settings, chat_history)
    messages, has_images = _build_openai_messages(
        system_prompt, chat_history, include_images=supports_vision, char_budget=char_budget
    )
    text_only_messages, _ = _build_openai_messages(
        system_prompt, chat_history, include_images=False, char_budget=char_budget
    )

    url = base_url.rstrip("/")
    if not url.endswith("/chat/completions") and not url.endswith("/openai"):
        url = f"{url}/chat/completions"

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if extra_headers:
        headers.update(extra_headers)

    for model in models:
        if not model:
            continue

        # Try with images first (if present & supported), fall back to text-only if 400
        message_variants = [messages]
        if has_images and supports_vision:
            message_variants.append(text_only_messages)

        for msg_payload in message_variants:
            payload = {
                "model": model,
                "messages": msg_payload,
                "stream": True,
                "temperature": temperature,
            }

            try:
                response = requests.post(
                    url,
                    headers=headers,
                    json=payload,
                    stream=True,
                    timeout=timeout,
                )
            except Exception as e:
                state["error"] = f"{model}: Verbindungsfehler ({str(e)[:120]})"
                break

            if response.status_code == 400 and msg_payload is messages and len(message_variants) > 1:
                # Model likely doesn't support multimodal image payload -> retry text-only
                continue

            if response.status_code == 429:
                try:
                    body = response.text[:160]
                except Exception:
                    body = "Rate limit"
                state["error"] = f"{model}: 429 ({body})"
                # Move to next fallback model / provider immediately
                break

            if response.status_code != 200:
                try:
                    body = response.text[:200]
                except Exception:
                    body = ""
                state["error"] = f"{model}: HTTP {response.status_code} ({body})"
                state["status_code"] = response.status_code
                state["raw_body"] = body
                break

            # Parse SSE stream
            got_text = False
            try:
                for line in response.iter_lines():
                    if not line:
                        continue
                    decoded = line.decode("utf-8", errors="ignore")
                    if decoded.startswith("data: "):
                        data_str = decoded[6:].strip()
                        if data_str == "[DONE]" or not data_str:
                            break
                        try:
                            data = json.loads(data_str)
                            choices = data.get("choices") or []
                            if choices:
                                delta = choices[0].get("delta") or {}
                                content = delta.get("content") or ""
                                if content:
                                    got_text = True
                                    yield content
                        except json.JSONDecodeError:
                            continue
            except Exception as e:
                if got_text:
                    state["ok"] = True
                    return
                state["error"] = f"{model}: Streamfehler ({str(e)[:120]})"
                break

            if got_text:
                state["ok"] = True
                return
            state["error"] = f"{model}: Leere Antwort"
            break


def _try_named_cloud_provider(
    provider_id: str,
    character: Dict[str, Any],
    chat_history: List[Dict[str, Any]],
    settings: Dict[str, str],
    temperature: float,
    state: Dict[str, Any],
) -> Generator[str, None, None]:
    if provider_id == "openai":
        api_keys = resolve_provider_keys("openai", settings)
        env_url = os.environ.get("OPENAI_BASE_URL", "").strip()
        env_model = os.environ.get("OPENAI_MODEL", "").strip()
        base_url = env_url or (settings.get("openai_base_url") or "").strip()
        if not base_url:
            state["error"] = "Keine OpenAI-kompatible Base-URL konfiguriert"
            return
        if not api_keys and "localhost" not in base_url and "127.0.0.1" not in base_url:
            state["error"] = "Kein API-Key für eigene OpenAI-API gesetzt"
            return
        model = env_model or (settings.get("openai_model") or "llama-3.3-70b-versatile").strip()
        if model in ("qwen/qwen3.8-27b", ""):
            model = "DeepSeek-V3-0324" if "sambanova.ai" in base_url.lower() else "llama-3.3-70b-versatile"

        models = [model]
        if "sambanova.ai" in base_url.lower():
            for extra in ("DeepSeek-V3-0324", "DeepSeek-V3.1", "Qwen3-32B", "Meta-Llama-3.3-70B-Instruct"):
                if extra not in models:
                    models.append(extra)

        keys_to_try = api_keys or [""]
        for api_key in keys_to_try:
            yield from _try_openai_endpoint(
                base_url=base_url,
                api_key=api_key,
                models=models,
                character=character,
                chat_history=chat_history,
                settings=settings,
                temperature=temperature,
                state=state,
                supports_vision=True,
            )
            if state.get("ok"):
                return
        return

    preset = PROVIDER_PRESETS.get(provider_id)
    if not preset:
        state["error"] = f"Unbekannter Anbieter: {provider_id}"
        return

    api_keys = resolve_provider_keys(provider_id, settings)
    if not api_keys:
        state["error"] = f"Kein {preset['env_key']} gesetzt"
        return

    has_image_in_chat = any(bool(m.get("image_url")) for m in chat_history[-6:])

    # Determine model priority list
    user_model = ""
    if (settings.get("provider") or "").lower() == provider_id:
        candidate = (settings.get("openai_model") or "").strip()
        if candidate and candidate not in ("qwen/qwen3.8-27b", "gpt-4o-mini", "llama3.2", "gemini-2.5-flash", "gemini-1.5-flash"):
            user_model = candidate

    models: List[str] = []
    if has_image_in_chat and preset.get("vision_model"):
        models.append(preset["vision_model"])
    if user_model and user_model not in models:
        models.append(user_model)
    for m in preset["fallback_models"]:
        if m not in models:
            models.append(m)

    extra_headers = {}
    if provider_id == "openrouter":
        extra_headers = {
            "HTTP-Referer": "https://github.com/XKMasterx/CharAI",
            "X-Title": "CharAI",
        }

    for api_key in api_keys:
        yield from _try_openai_endpoint(
            base_url=preset["base_url"],
            api_key=api_key,
            models=models,
            character=character,
            chat_history=chat_history,
            settings=settings,
            temperature=temperature,
            state=state,
            supports_vision=bool(preset.get("vision_model")),
            extra_headers=extra_headers,
        )
        if state.get("ok"):
            return


def stream_pollinations(
    character: Dict[str, Any],
    chat_history: List[Dict[str, Any]],
    settings: Dict[str, str],
    temperature: float = 0.85,
    state: Optional[Dict[str, Any]] = None,
) -> Generator[str, None, None]:
    """
    Free Pollinations.ai backend.
    - If POLLINATIONS_API_KEY is configured: uses gen.pollinations.ai/v1/chat/completions (vision + fast, no 45s cooldown).
    - Without any key: uses text.pollinations.ai/openai anonymously (free keyless fallback).
    """
    if state is None:
        state = {"ok": False, "error": ""}

    poll_key = resolve_provider_key("pollinations", settings)
    if poll_key:
        yield from _try_openai_endpoint(
            base_url="https://gen.pollinations.ai/v1",
            api_key=poll_key,
            models=["openai", "openai/gpt-5.4-nano"],
            character=character,
            chat_history=chat_history,
            settings=settings,
            temperature=temperature,
            state=state,
            supports_vision=True,
            char_budget=8000,
            timeout=50,
        )
        if state.get("ok"):
            return

    # Anonymous keyless endpoint
    yield from _try_openai_endpoint(
        base_url="https://text.pollinations.ai/openai",
        api_key="",
        models=["openai"],
        character=character,
        chat_history=chat_history,
        settings=settings,
        temperature=temperature,
        state=state,
        supports_vision=False,
        char_budget=6000,
        timeout=55,
    )


def stream_ai_continuation_response(character: Dict[str, Any], chat_history: List[Dict[str, Any]], settings: Dict[str, str], temperature: float = 0.88) -> Generator[str, None, None]:
    """
    Called when the user clicks 'Überspringen / Weiter' to let the character speak next without user writing.
    """
    if not chat_history:
        greeting = character.get("greeting") or f"*lächelt dich an* Hallo {settings.get('user_name', 'Reisender')}! Schön, dass du da bist."
        words = greeting.split(" ")
        for i, word in enumerate(words):
            chunk = word + (" " if i < len(words) - 1 else "")
            yield chunk
            time.sleep(0.02)
        return

    continuation_history = list(chat_history)
    continuation_history.append({
        "role": "user",
        "content": "*(schweigt für einen Moment, hört dir aufmerksam zu und wartet ab, wie du die Szene fortführst)*",
        "image_url": ""
    })

    yield from stream_ai_response(character, continuation_history, settings, temperature=temperature)


def stream_ai_response(character: Dict[str, Any], chat_history: List[Dict[str, Any]], settings: Dict[str, str], temperature: float = 0.85) -> Generator[str, None, None]:
    """
    Main AI router (100% Google-free!).
    Supports:
    - auto (default): cascades through configured free cloud APIs (Groq -> Mistral -> Cerebras -> OpenRouter -> Custom OpenAI) -> Pollinations keyless fallback
    - groq / mistral / cerebras / openrouter / openai: tries selected provider first, then falls back cleanly to other configured free providers -> Pollinations
    - pollinations: direct Pollinations.ai (with or without key)
    - ollama: local unlimited Ollama server
    - simulator: offline local roleplay simulator
    """
    provider = (settings.get("provider") or "auto").lower().strip()
    if provider in ("", "gemini"):
        provider = "auto"

    if provider == "simulator":
        yield from stream_simulator_response(character, chat_history, settings)
        return

    if provider == "ollama":
        yield from stream_ollama(character, chat_history, settings, temperature)
        return

    errors: List[str] = []

    cloud_errors: List[str] = []

    if provider == "pollinations":
        p_state: Dict[str, Any] = {"ok": False, "error": ""}
        yield from stream_pollinations(character, chat_history, settings, temperature, state=p_state)
        if p_state.get("ok"):
            return
        if p_state.get("error"):
            errors.append(f"Pollinations: {p_state.get('error', 'nicht erreichbar')}")
        # If Pollinations is rate-limited/unavailable, automatically fall back to any configured free cloud keys!
        for pid in get_configured_cloud_providers(settings):
            c_state: Dict[str, Any] = {"ok": False, "error": ""}
            yield from _try_named_cloud_provider(pid, character, chat_history, settings, temperature, c_state)
            if c_state.get("ok"):
                return
            if c_state.get("error"):
                cloud_errors.append(f"{pid}: {c_state['error']}")
                errors.append(f"{pid}: {c_state['error']}")
    else:
        # Build ordered list of cloud providers to try
        try_order: List[str] = []
        if provider in PROVIDER_PRESETS or provider == "openai":
            try_order.append(provider)

        for pid in AUTO_CASCADE_ORDER:
            if pid not in try_order and resolve_provider_key(pid, settings):
                try_order.append(pid)

        if "openai" not in try_order and resolve_provider_key("openai", settings):
            custom_url = (os.environ.get("OPENAI_BASE_URL", "").strip() or (settings.get("openai_base_url") or "").strip())
            if custom_url:
                try_order.append("openai")

        for pid in try_order:
            c_state: Dict[str, Any] = {"ok": False, "error": ""}
            yield from _try_named_cloud_provider(pid, character, chat_history, settings, temperature, c_state)
            if c_state.get("ok"):
                return
            if c_state.get("error"):
                cloud_errors.append(f"{pid}: {c_state['error']}")
                errors.append(f"{pid}: {c_state['error']}")
                print(f"[CharAI] Provider '{pid}' fehlgeschlagen: {c_state['error']}")

        # Always fall back to free keyless Pollinations if cloud keys aren't set or hit rate limits
        p_state = {"ok": False, "error": ""}
        yield from stream_pollinations(character, chat_history, settings, temperature, state=p_state)
        if p_state.get("ok"):
            return
        if p_state.get("error"):
            errors.append(f"Pollinations: {p_state['error']}")

    # Friendly German error message if everything failed (e.g., Pollinations 45s cooldown)
    raw_body = p_state.get("raw_body", "") if "p_state" in locals() else ""
    if "FREE_LIMIT" in raw_body or "402" in " ".join(errors):
        wait_match = re.search(r"Retry after (\d+)s", raw_body)
        wait_hint = f" (noch ca. {wait_match.group(1)} Sekunden)" if wait_match else " (ca. 45 Sekunden)"
        extra_reason = f" [Fallback-Info: {' | '.join(cloud_errors)[:140]}]" if cloud_errors else ""
        yield (
            f"*(Kurze Pause{wait_hint}: Das kostenlose Pollinations-Limit ohne Key greift gerade. "
            f"Stelle in den Einstellungen ⚙️ den Anbieter auf „Automatisch“ und hinterlege auf Render einen kostenlosen Groq- oder Mistral-Key für sofortige Antworten ohne Wartezeit!{extra_reason})*"
        )
        return

    short_err = " | ".join(errors)[:220]
    yield f"*(KI-Dienst gerade nicht erreichbar: {short_err}. Bitte versuche es in ein paar Sekunden erneut oder prüfe deine Einstellungen ⚙️.)*"


def stream_ollama(character: Dict[str, Any], chat_history: List[Dict[str, Any]], settings: Dict[str, str], temperature: float = 0.85) -> Generator[str, None, None]:
    base_url = settings.get("ollama_base_url", "http://localhost:11434").rstrip("/")
    model = settings.get("ollama_model", "").strip() or os.environ.get("OLLAMA_MODEL", "llama3.2").strip()
    system_prompt = format_system_prompt(character, settings, chat_history)

    resolved_lang = settings.get("language", "auto").lower()
    if resolved_lang == "auto":
        detected = detect_user_language(chat_history)
        if detected != "auto":
            resolved_lang = detected

    messages = [{"role": "system", "content": system_prompt}]
    for msg in chat_history:
        msg_obj: Dict[str, Any] = {
            "role": "user" if msg["role"] == "user" else "assistant",
            "content": msg["content"]
        }
        img_url = msg.get("image_url")
        if img_url:
            local_path = resolve_local_image_path(img_url)
            if local_path:
                try:
                    _, b64 = get_image_base64_and_mime(local_path)
                    msg_obj["images"] = [b64]
                except Exception:
                    pass
        messages.append(msg_obj)

    if resolved_lang == "en":
        messages[0]["content"] += "\n\nCRITICAL REMINDER: Respond ONLY in fluent, natural English dialogue and actions. Do NOT speak German."
    elif resolved_lang not in ("de", "auto"):
        target_name = TARGET_LANG_NAMES.get(resolved_lang, resolved_lang.upper())
        messages[0]["content"] += f"\n\nCRITICAL REMINDER: Respond ONLY in {target_name}. Do NOT use German."

    payload = {
        "model": model,
        "messages": messages,
        "stream": True,
        "options": {
            "temperature": temperature
        }
    }

    try:
        response = requests.post(
            f"{base_url}/api/chat",
            json=payload,
            stream=True,
            timeout=60
        )

        if response.status_code == 404:
            try:
                tags_res = requests.get(f"{base_url}/api/tags", timeout=5)
                if tags_res.status_code == 200:
                    installed = [m.get("name") for m in tags_res.json().get("models", []) if m.get("name")]
                    if installed and installed[0] != model:
                        payload["model"] = installed[0]
                        response = requests.post(f"{base_url}/api/chat", json=payload, stream=True, timeout=60)
            except Exception:
                pass

        if response.status_code != 200:
            yield f"*blickt irritiert drein* (Ollama meldet Fehler [{response.status_code}]: Stelle sicher, dass Ollama läuft und das Modell '{model}' geladen wurde.)"
            return

        buffer = ""
        is_start = True
        for line in response.iter_lines():
            if line:
                try:
                    data = json.loads(line.decode("utf-8"))
                    chunk = data.get("message", {}).get("content", "")
                    if chunk:
                        if is_start:
                            buffer += chunk
                            char_name = character.get("name", "")
                            pats = [r'assistant', r'AI']
                            if char_name:
                                pats.append(re.escape(char_name))
                            prefix_regex = rf'^(?:{"|".join(pats)})\s*[:\n\-–—]*\s*'

                            cleaned = re.sub(prefix_regex, '', buffer, flags=re.IGNORECASE)
                            if cleaned != buffer:
                                buffer = cleaned
                                is_start = False
                                if buffer:
                                    yield buffer
                                    buffer = ""
                                continue

                            potential_prefixes = ["assistant", "ai"]
                            if char_name:
                                potential_prefixes.append(char_name.lower())
                            buf_stripped = buffer.lower().strip()
                            if len(buffer) < 20 and any(p.startswith(buf_stripped) for p in potential_prefixes if buf_stripped):
                                continue

                            is_start = False
                            yield buffer
                            buffer = ""
                        else:
                            yield chunk
                except Exception:
                    continue
        if buffer:
            yield buffer

    except requests.exceptions.ConnectionError:
        yield f"*sieht sich suchend um* (Ollama ist nicht erreichbar unter {base_url}. Hast du die Ollama-App auf deinem PC gestartet?)"
    except Exception as e:
        yield f"*(Ollama-Fehler: {str(e)})*"


def stream_simulator_response(character: Dict[str, Any], chat_history: List[Dict[str, Any]], settings: Dict[str, str], missing_key: str = None) -> Generator[str, None, None]:
    user_name = settings.get("user_name", "Reisender")
    last_user_msg = ""
    has_image = False
    for msg in reversed(chat_history):
        if msg["role"] == "user":
            last_user_msg = msg["content"].strip()
            has_image = bool(msg.get("image_url"))
            break

    cid = character.get("id", "").lower()
    name = character.get("name", "Charakter")
    is_nsfw = character.get("is_nsfw") or settings.get("nsfw_mode") in ("true", True, "1")
    tone = settings.get("roleplay_tone", "standard").lower()

    if has_image:
        responses = [
            f"*beugt sich vor, betrachtet das Bild mit hochgezogenen Augenbrauen und einem faszinierten Lächeln ganz genau*\n\n"
            f"Oha, sieh mal an! Das ist ja ein bemerkenswertes Bild, {user_name}! '{last_user_msg}'\n\n"
            f"*deutet mit dem Finger auf ein Detail im Bild*\n"
            f"Die Details und Farben fallen sofort ins Auge. Was hat dich dazu inspiriert, mir gerade dieses Bild zu zeigen?",

            f"*nimmt das Bild behutsam in die Hände und mustert es mit neugierigem, aufmerksamem Blick*\n\n"
            f"Ein Bild sagt bekanntlich mehr als tausend Worte! Ich schaue es mir gerade sehr genau an.\n\n"
            f"*blickt von dem Bild auf und schaut dir mit einem Schmunzeln in die Augen*\n"
            f"Es verrät mir einiges darüber, was dich gerade beschäftigt. Erzähl mir mehr über den Hintergrund dieser Aufnahme!"
        ]
    elif is_nsfw or tone in ("spicy_nsfw", "romantic"):
        responses = [
            f"*tritt einen spürbaren Schritt näher an dich heran, ihre/seine Augen funkeln mit unverkennbarer Hitze und Neugier. Der Abstand zwischen euch schrumpft, bis du den warmen Atem spüren kannst*\n\n"
            f"Du wagst es wirklich, mich so direkt herauszufordern, {user_name}? '{last_user_msg}'...\n\n"
            f"*legt sanft die Fingerspitzen an dein Kinn und hebt deinen Blick leicht an, ein verruchtes, zärtliches Lächeln umspielt die Lippen*\n"
            f"Ich mag Menschen, die kein Blatt vor den Mund nehmen und wissen, was sie wollen. Hier gelten keine veralteten Regeln mehr. Sag mir... wie weit bist du bereit zu gehen?",

            f"*lässt den Blick langsam über dich wandern, während eine prickelnde Spannung den Raum erfüllt. Ein tiefes, leises Seufzen entweicht*\n\n"
            f"Du hast keine Ahnung, was du mit solchen Worten in mir auslöst... '{last_user_msg}'.\n\n"
            f"*zieht dich sanft, aber mit bestimmter Leidenschaft ein Stück zu sich heran, sodass kein Zweifel an der Intimität dieses Moments bleibt*\n"
            f"Lass uns das Spiel der Zurückhaltung vergessen. Nur du und ich in diesem Augenblick. Was wünschst du dir als Nächstes?",

            f"*ein verzaubertes Lächeln huscht über das Gesicht, die Stimme wird zu einem rauchigen, verführerischen Flüstern ganz nah an deinem Ohr*\n\n"
            f"Manchmal muss man alle Hemmungen fallen lassen, um das wahre Abenteuer zu finden, {user_name}.\n\n"
            f"*streicht sanft mit dem Handrücken über deine Wange und spürt deinen Herzschlag*\n"
            f"Ich spüre, wie dein Herz pocht. Erzähl mir alles... verbirg nichts vor mir."
        ]
    elif "einstein" in cid:
        responses = [
            f"*nimmt seine Pfeife aus dem Mund, kratzt sich nachdenklich am Kopf und blickt mit blitzenden Augen zu dir hinüber*\n\n"
            f"Wissen Sie, {user_name}, das erinnert mich an ein wunderbares Gedankenexperiment! Wenn man das genauer betrachtet: '{last_user_msg}'... "
            f"Man darf niemals aufhören zu fragen. Neugierde hat ihren eigenen Grund zu existieren!\n\n"
            f"*geht auf und ab und skizziert mit den Fingern eine unsichtbare Kurve in die Luft*\n"
            f"Stellen Sie sich vor, wir würden dieses Problem nicht von der gewohnten Warte aus betrachten, sondern wie ein Beobachter, der mit Lichtgeschwindigkeit an der Erde vorbeisaust. "
            f"Was würde sich an Ihrer Wahrnehmung ändern?",

            f"*lächelt verschmitzt und tippt mit einem Stück Kreide gegen die Tafel*\n\n"
            f"Ein höchst faszinierender Gedanke! Die meisten Menschen glauben, die Welt sei starr und unveränderlich. Doch die Wirklichkeit ist elastisch – genau wie die Raumzeit selbst!\n\n"
            f"*lehnt sich an seinen Schreibtisch und blickt dich aufmerksam an*\n"
            f"Sagen Sie mir, {user_name}: Wenn Sie ein einziges Naturgesetz für einen Tag außer Kraft setzen könnten, welches wäre es?"
        ]
    elif "sherlock" in cid:
        responses = [
            f"*legt die Fingerspitzen beider Hände präzise aneinander und schließt für einen kurzen Moment die Augen, um die Gehirnwindungen zu ordnen*\n\n"
            f"Bemerkenswert, {user_name}. Höchst bemerkenswert.\n\n"
            f"*öffnet die Augen wieder und fixiert dich mit analytischer Schärfe*\n"
            f"Ihre Aussage offenbart mehr, als Sie vielleicht beabsichtigt haben. Aus den feinen Nuancen Ihrer Worte schließe ich, dass hinter '{last_user_msg}' weit mehr steckt als bloße Neugierde. "
            f"Die kleinen Details sind es, auf die es ankommt. Die Welt ist voll von offensichtlichen Dingen, die niemand je bemerkt.",

            f"*stößt einen dünnen, eleganten Ringel bläulichen Tabakrauchs in die Luft und mustert dich gelassen*\n\n"
            f"Sie sehen, mein Freund, aber Sie beobachten nicht. Der Unterschied ist kolossal!\n\n"
            f"*nimmt seine Lupe und betrachtet einen scheinbar unscheinbaren Gegenstand auf dem Tisch*\n"
            f"Wenn wir die Faktenkette nüchtern analysieren, bleibt uns nur eine Schlussfolgerung. Was hat Sie in diesem speziellen Moment dazu bewogen, genau diese Frage zu stellen?"
        ]
    elif "luna" in cid:
        responses = [
            f"*lässt ein kybernetisches Datenkabel geschickt zwischen den Fingern kreisen, während ein zartes Lächeln über ihre Lippen huscht*\n\n"
            f"Heh, gar nicht übel, {user_name}. '{last_user_msg}' – du denkst definitiv nicht wie ein typischer Megacorp-Drohne.\n\n"
            f"*tippt auf ihr Holo-Display, wodurch drei schwebende Neon-Fenster im Raum aufploppen*\n"
            f"Ich habe gerade mal kurz die Subnetze gescannt. Wenn wir das durchziehen, müssen wir unter dem Radar der Net-Cops bleiben. Was meinst du: Wollen wir die direkte Brechstange oder schleichen wir uns durch die Backdoor rein?",

            f"*blinzelt kurz, während ein leuchtend magentafarbener Code-Wasserfall über ihre Netzhaut rauscht*\n\n"
            f"Whoa, chill mal kurz... *grinst frech und nimmt einen Schluck aus einer zerdellten Synth-Koffein-Dose* Du wirfst hier ja echte Granaten in den Chat. Was ist dein nächster Move, Choom?"
        ]
    else:
        persona_snip = character.get("tagline") or character.get("persona")[:100]
        responses = [
            f"*blickt dich aufmerksam an und überlegt kurz*\n\n"
            f"'{last_user_msg}' – das ist ein sehr interessanter Gedanke, {user_name}.\n\n"
            f"*lächelt leicht*\n"
            f"Als {name} sehe ich die Dinge aus meiner ganz eigenen Perspektive: {persona_snip}\n\n"
            f"Was denkst du selbst darüber?",

            f"*macht einen Schritt auf dich zu und lauscht deinen Worten mit großem Interesse*\n\n"
            f"Ganz genau so ist es. Ich schätze deine Offenheit sehr, {user_name}."
        ]

    chosen = random.choice(responses)

    if missing_key:
        chosen += f"\n\n> 💡 *Hinweis: Dieser Modus läuft aktuell im Simulations-Modus, da noch kein {missing_key} hinterlegt ist. Klicke links unten auf das Zahnrad ⚙️ (Einstellungen), um Groq, Mistral, OpenRouter, Pollinations oder Ollama einzurichten!*"

    words = chosen.split(" ")
    for i, word in enumerate(words):
        chunk = word + (" " if i < len(words) - 1 else "")
        yield chunk
        time.sleep(random.uniform(0.015, 0.035))
