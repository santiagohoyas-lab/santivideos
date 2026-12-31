from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import List, Optional, Literal
import logging
import requests
import re
import json
import urllib.parse
import html
import os
import time
import hashlib
import threading
from pathlib import Path

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ==================== FILE-BASED CACHE ====================
CACHE_DIR = Path(os.environ.get("CACHE_DIR", Path.cwd() / "cache"))
CACHE_DIR.mkdir(parents=True, exist_ok=True)
CACHE_TTL_SECONDS = 3600  # 1 hora
_cache_locks = {}  # per-key locks to avoid duplicate fetches

def _cache_key(query: str, platform: str, lang: str, max_results: int) -> str:
    raw = f"{query}|{platform}|{lang}|{max_results}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]

def _cache_path(key: str) -> Path:
    return CACHE_DIR / f"{key}.json"

def _cache_meta_path(key: str) -> Path:
    return CACHE_DIR / f"{key}.meta.json"

def _read_cache(key: str):
    """Returns (data, age_seconds) or (None, None) if missing/expired."""
    path = _cache_path(key)
    meta_path = _cache_meta_path(key)
    if not path.exists() or not meta_path.exists():
        return None, None
    try:
        with open(meta_path, "r") as f:
            meta = json.load(f)
        ts = meta.get("timestamp", 0)
        age = time.time() - ts
        if age > CACHE_TTL_SECONDS:
            return None, age  # expired but return age for stale-while-revalidate
        with open(path, "r") as f:
            data = json.load(f)
        # Convert dicts back to VideoResult objects
        data["videos"] = [VideoResult(**v) for v in data["videos"]]
        return data, age
    except Exception:
        return None, None

def _write_cache(key: str, data: dict):
    """Atomically write cache file + metadata."""
    path = _cache_path(key)
    meta_path = _cache_meta_path(key)
    tmp_path = path.with_suffix(".tmp")
    tmp_meta = meta_path.with_suffix(".tmp")
    try:
        # Convert Pydantic models to dicts
        serializable = {
            "videos": [v.model_dump() if hasattr(v, 'model_dump') else v for v in data["videos"]],
            "has_more": data["has_more"]
        }
        with open(tmp_path, "w") as f:
            json.dump(serializable, f, ensure_ascii=False)
        with open(tmp_meta, "w") as f:
            json.dump({"timestamp": time.time()}, f)
        # Atomic replace on Windows requires removing destination first
        if path.exists():
            path.unlink()
        if meta_path.exists():
            meta_path.unlink()
        tmp_path.replace(path)
        tmp_meta.replace(meta_path)
    except Exception as e:
        logger.warning(f"Cache write failed: {e}")

def _get_lock(key: str) -> threading.Lock:
    """Get per-key lock to prevent duplicate concurrent fetches."""
    if key not in _cache_locks:
        _cache_locks[key] = threading.Lock()
    return _cache_locks[key]

def cached_search(key: str, fetch_fn, max_results: int, platform: str = "youtube"):
    """
    Stale-while-revalidate cache pattern:
    - If fresh cache: return immediately, trigger async refresh
    - If stale cache: return stale, trigger sync refresh (wait for it)
    - If no cache: fetch synchronously
    """
    data, age = _read_cache(key)
    lock = _get_lock(key)
    
    if data is not None and age is not None and age <= CACHE_TTL_SECONDS:
        # Fresh cache - return immediately, refresh in background
        logger.info(f"Cache HIT fresh: {key} (age={age:.0f}s)")
        if not lock.locked():  # only refresh if not already refreshing
            threading.Thread(target=_background_refresh, args=(key, fetch_fn, max_results, platform), daemon=True).start()
        return data["videos"], data["has_more"]
    
    # Stale or no cache - need to fetch
    if data is not None:
        logger.info(f"Cache STALE: {key} (age={age:.0f}s), fetching fresh...")
    else:
        logger.info(f"Cache MISS: {key}, fetching...")
    
    # Use lock to prevent multiple simultaneous fetches for same key
    with lock:
        # Double-check after acquiring lock
        data, age = _read_cache(key)
        if data is not None and age is not None and age <= CACHE_TTL_SECONDS:
            return data["videos"], data["has_more"]
        
        # Actually fetch
        try:
            videos, has_more = fetch_fn()
            result = {"videos": videos, "has_more": has_more}
            _write_cache(key, result)
            return videos, has_more
        except Exception as e:
            logger.error(f"Fetch failed for {key}: {e}")
            # Return stale data if available
            if data is not None:
                logger.warning(f"Returning stale cache for {key}")
                return data["videos"], data["has_more"]
            raise

def _background_refresh(key: str, fetch_fn, max_results: int, platform: str):
    """Refresh cache in background without blocking."""
    lock = _get_lock(key)
    if lock.locked():
        return  # already refreshing
    with lock:
        try:
            logger.info(f"Background refresh: {key}")
            videos, has_more = fetch_fn()
            _write_cache(key, {"videos": videos, "has_more": has_more})
            logger.info(f"Background refresh done: {key} ({len(videos)} videos)")
        except Exception as e:
            logger.warning(f"Background refresh failed for {key}: {e}")

app = FastAPI(
    title="Magic Search API",
    description="API para buscar técnicas de magia en video.",
    version="1.3.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class VideoResult(BaseModel):
    title: str
    url: str
    snippet: str
    platform: str
    thumbnail: Optional[str] = None
    duration: Optional[str] = None


class MagicSearchResponse(BaseModel):
    query: str
    platform: str
    lang: str
    page: int
    per_platform: int
    videos: List[VideoResult]
    has_more: bool


def clean_text(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", text or "")
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _norm_duration(value):
    # Normaliza duraciones tipo "34:9" -> "34:09", "16:9" -> "16:09",
    # mantiene "1:29:22", "02:15:25", "02:00", etc.
    if not isinstance(value, str):
        return value
    parts = value.split(":")
    if len(parts) < 2:
        return value
    return ":".join([parts[0]] + [p.zfill(2) for p in parts[1:]])


SYNONYMS = {
    "empalme": ["palm", "palming", "empalme"],
    "palm": ["palm", "palming", "empalme", "偷牌", "掌心隐藏"],
    "doble": ["double", "doble"],
    "lift": ["lift"],
    "mezcla": ["shuffle", "mezcla", "洗牌"],
    "baraja": ["deck", "card", "cards", "baraja"],
    "carta": ["card", "carta"],
    "cartas": ["card", "cards", "cartas"],
    "forzaje": ["force", "forcing", "forzaje", "强制牌"],
    "force": ["force", "forcing", "forzaje", "强制牌"],
    "falso": ["false", "falso"],
    "corte": ["cut", "corte", "假切"],
    "cambio": ["change", "cambio", "换牌"],
    "change": ["change", "cambio", "换牌"],
    "desaparicion": ["vanish", "desaparicion", "desaparición", "消失"],
    "desaparición": ["vanish", "desaparicion", "desaparición", "消失"],
    "vanish": ["vanish", "desaparicion", "desaparición", "消失"],
    "aparicion": ["appearance", "aparicion", "aparición", "出现"],
    "aparición": ["appearance", "aparicion", "aparición", "出现"],
    "appearance": ["appearance", "aparicion", "aparición", "出现"],
    "control": ["control", "控牌", "底控", "顶控"],
    "palming": ["palming", "palm", "偷牌", "掌心隐藏"],
}

GENERIC_TOKENS = {"card", "cards", "carta", "cartas", "magic", "magia", "tutorial", "trick", "trucos", "cartomagia", "para", "con", "como", "the", "and", "de", "del"}
NEGATIVE_HINTS = [
    "英雄联盟", "league of legends", "lpl", "直播回放", "电竞", "gameplay",
    "loreal", "l'oreal", "revitalift", "eye lift", "face lift", "facelift",
    "skincare", "makeup", "beauty", "cosmetic", "workout", "fitness", "gym",
    "lift carry", "deadlift", "powerlift", "weightlift",
    "elevator", "ascensor", "lifting facial", "lifting facial",
    "golazo", "gol", "football", "fútbol", "futbol", "soccer", "partido", "jugador", "equipo", "liga", "champions", "mundial", "copa", "marcador", "golpeo", "remate", "voleo", "cabeceo",
    " Álvaro ", " morata ", " messi ", " ronaldo ", " mbappe ",
    "王者时刻", "五杀", "击杀", "对弈", "集锦", "排位", "主播",
]


def _tokenize(text: str) -> List[str]:
    return [t for t in re.findall(r"[a-zA-Z0-9áéíóúüñÁÉÍÓÚÜÑ]+", (text or "").lower()) if len(t) > 2]


def _is_known_technique_query(q: str) -> bool:
    """Detecta si el query es una técnica de magia conocida (todos sus tokens están en SYNONYMS).
    En ese caso, permitimos señales débiles (tutorial, explicación, etc.) porque
    el usuario busca explícitamente esa técnica de magia."""
    toks = [t for t in _tokenize(q) if t not in GENERIC_TOKENS]
    if not toks:
        return False
    # Build set of all synonym keys and values
    all_synonyms = set(SYNONYMS.keys())
    for vals in SYNONYMS.values():
        all_synonyms.update(vals)
    return all(t in all_synonyms for t in toks)


def _is_relevant_video(query: str, title: str, snippet: str = "") -> bool:
    tokens = [t for t in _tokenize(query) if t not in GENERIC_TOKENS]
    if not tokens:
        return True
    haystack = f"{title} {snippet}".lower()

    # Señales de magia FUERTES (solas bastan para validar relevancia)
    core_magic_signals = [
        "magic", "card", "trick", "sleight", "magia", "carta", "cartomagia",
        "纸牌", "魔术", "手法", "magician", "mago", "illusion", "ilusion",
        "mentalism", "mentalismo", "coin", "cardistry", "cards",
        "硬币", "扑克", "纸币", "魔术师", "近景", "讲座", "教学", "流程", "表演",
        "fism", "fool", "penn", "teller", "aces", "assembly", "matrix",
        "lecture", "championship", "close-up", "closeup",
        "canvas", "lienzo", "transpotravel", "transpo", "pygmalion", "pigmalion",
        "fade to black", "oil and water", "assembly", "aces",
        "fool us", "penn & teller", "penn and teller", "magic castle",
        "campeón", "campeon", "world champion",
        "micromagia", "micro magia", "close up", "close-up", "cartomagia",
        # Términos de técnicas conocidas (del diccionario SYNONYMS)
        "empalme", "palming",
        "mezcla", "shuffle", "baraja", "deck", "forzaje", "force",
        "falso", "false", "corte", "cut", "cambio", "change",
        "desaparicion", "desaparición", "vanish", "aparicion", "aparición", "appearance",
        "technique", "truco", "trucos", "técnica", "tecnica", "explained", "explanation",
        # Términos españoles de magia adicionales (nombres de rutinas clásicas, etc.)
        "ases", "four aces", "4 ases", "oil and water", "agua y aceite", "agua y aceites",
        "engañanos", "engáñanos", "fool us", "penn y teller", "penn and teller",
        "ilusionismo", "magia cerca", "magia de cerca", "cartomago",
        "matriz", "matrix", "transpo", "transposición", "transposicion",
        "producción", "produccion", "aparición", "aparicion", "desaparición", "desaparicion",
        "cambio de carta", "cambio color", "color change", "double lift", "doble lift",
        "false shuffle", "falso shuffle", "falsa mezcla", "control de carta", "control carta",
        # Términos chinos de magia/cartomagia (Bilibili/Youku)
        "强制牌", "换牌", "假切", "洗牌", "控牌", "底控", "顶控", "偷牌", "换张",
        "翻牌", "双翻", "多重翻", "翻转", "迁移", "穿越", "消失", "出现", "变色",
        "飞牌", "弹牌", "弹射", "弹指", "弹弓", "单手", "单手切", "单手洗",
        "花式", "花式切", "花式洗", "彩带", "绳结", "绳子", "硬币魔术", "硬币技巧",
        "近景魔术", "台上魔术", "舞台魔术", "街头魔术", "魔术教学", "魔术揭秘",
        "手法教学", "基本功", "进阶", "基础", "技巧", "演示", "讲解", "解析",
    ]

    # Señales de magia DÉBILES (requieren una señal fuerte para validar)
    # Ej: "entrevista" sola no basta, pero "entrevista de magia" sí.
    weak_magic_signals = [
        "entrevista", "interview", "conferencia", "conference", "masterclass",
        "demo", "demostración", "demostracion", "performance", "actuación", "actuacion",
        "show", "espectáculo", "espectaculo", "rutina", "routine",
        "secreto", "secret", "explicación", "explicacion", "tutorial",
        "charla", "talk", "presentación", "presentacion", "webinar",
    ]

    all_magic_signals = core_magic_signals + weak_magic_signals

    # Specific false-positive domains that override core magic signals:
    # - MTG has "magic" in titles but is not card magic
    # - Dance videos have "教学" (tutorial) but are not magic tutorials
    # These are hard-rejected regardless of core signals present
    MTG_HINTS = [
        "magic: the gathering", "mtg", "shuffle up & play", "commander", "edh", "planeswalker",
        "mana", "deckbuilding", "deck building", "booster", "draft", "standard", "modern",
        "pioneer", "legacy", "vintage", "pauper", "the professor", "command zone",
    ]
    DANCE_HINTS = [
        "house dance", "hip hop dance", "street dance", "choreography", "舞蹈教学", "舞蹈基础",
        "舞蹈动作", "舞者", "breaking", "popping", "locking", "krump", "waacking", "voguing",
        "shuffling dance", "melbourne shuffle", "cutting shapes", "running man", "t-step",
        "aprende a bailar", "baile shuffle", "tutorial de baile", "dance tutorial",
        "shuffle classes", "shuffling changed", "learn shuffle", "shuffle basics", "shuffle moves",
        "shuffler", "cutting shapes", "shapes dance", "dance duel", "tiktok dance",
        "cuttingshapes", "shuffle tutorial", "shuffle dance",
        "house shuffle", "shuffle! anime", "shuffle anime", "lucky star",
    ]
    
    if any(n.lower() in haystack for n in MTG_HINTS):
        return False
    if any(n.lower() in haystack for n in DANCE_HINTS):
        return False

    # General negative hints (only reject if no core magic signal)
    if any(n.lower() in haystack for n in NEGATIVE_HINTS):
        if not any(s in haystack for s in core_magic_signals):
            return False

    # Detectar si el query es una técnica conocida
    is_technique_query = _is_known_technique_query(query)
    signals_for_ambiguous = all_magic_signals if is_technique_query else core_magic_signals

    # "double lift" / "doble lift" con espacio: requiere contexto de magia.
    # Para técnicas conocidas, aceptamos señales débiles (tutorial, explicación).
    # Para otras búsquedas, exigimos señales fuertes.
    if ("double lift" in haystack or "doble lift" in haystack) and not any(s in haystack for s in signals_for_ambiguous):
        return False

    # "lift" solo: término ambiguo (ascensor, facial, gimnasio).
    # Si el query original contiene "lift" o "levanta", exige señal de magia.
    # Para técnicas conocidas, aceptamos señales débiles.
    query_has_lift = any(t in ("lift", "levanta", "levantar") for t in _tokenize(query))
    if query_has_lift and not any(s in haystack for s in signals_for_ambiguous):
        return False

    # "empalme": término ambiguo (magia vs fútbol/voleo).
    # Si el query es "empalme" y el título tiene términos de fútbol SIN otras señales de magia, rechazar.
    query_has_empalme = any(t == "empalme" for t in _tokenize(query))
    soccer_terms = ["golazo", "gol ", "football", "fútbol", "futbol", "soccer", "partido", "jugador", "equipo", "liga", "champions", "mundial", "copa", "marcador", "remate", "voleo", "cabeceo"]
    if query_has_empalme and any(st in haystack for st in soccer_terms):
        # Exigir al menos una señal de magia FUERTE adicional (no solo "empalme")
        other_magic = [s for s in core_magic_signals if s != "empalme"]
        if not any(s in haystack for s in other_magic):
            return False

    # "mezcla"/"shuffle": término ambiguo (magia vs música, construcción, cocina, motos, baile shuffle, etc.).
    # Si el query es "mezcla"/"shuffle"/"baraja"/"deck" y NO hay otra señal de magia FUERTE, rechazar.
    # IMPORTANTE: "shuffle" en cultura popular = Melbourne Shuffle (baile), NO mezcla de cartas.
    # Exigimos señales FUERTE (core_magic_signals), NO débiles (tutorial, etc.).
    query_has_mezcla = any(t in ("mezcla", "shuffle", "baraja", "deck") for t in _tokenize(query))
    if query_has_mezcla and len(tokens) <= 1:
        # Para queries de un solo token ambiguo ("mezcla", "shuffle", etc.), exigir al menos
        # una señal de magia FUERTE adicional en el título (no solo la propia técnica).
        # NO aceptamos señales débiles como "tutorial" porque "shuffle tutorial" = baile.
        other_magic = [s for s in core_magic_signals if s not in ("mezcla", "shuffle", "baraja", "deck")]
        if not any(s in haystack for s in other_magic):
            return False

    # REGLA GENERAL: Para queries de UN SOLO TOKEN que son técnicas conocidas,
    # exigir al menos una señal de magia (fuerte o débil) en el título.
    # Esto filtra falsos positivos para términos ambiguos como:
    # vanish (detergente, música, zapatos), force (fuerza, Star Wars), palm (palma, palm oil),
    # control (control remoto, control calidad), change (cambio moneda, cambio ropa),
    # corte (corte cabello, corte carne), falso (falso documento), etc.
    if is_technique_query and len(tokens) <= 1:
        # Excluir la propia técnica de las señales a buscar
        technique_terms = set()
        for t in tokens:
            technique_terms.update(SYNONYMS.get(t, [t]))
        other_signals = [s for s in signals_for_ambiguous if s not in technique_terms]
        if not any(s in haystack for s in other_signals):
            return False

    matched_groups = 0
    for t in tokens:
        candidates = SYNONYMS.get(t, [t])
        if any(c.lower() in haystack for c in candidates):
            matched_groups += 1

    needed = 1 if len(tokens) <= 1 else 2
    needed = min(needed, len(tokens))
    if matched_groups < needed:
        return False

    # Para búsquedas específicas (nombres propios), exige contexto de magia.
    # PERO si el nombre aparece como AUTOR/PROTAGONISTA (patrones "by", "de", "con", etc.)
    # o como nombre completo contiguo con separador de título, lo consideramos relevante.
    if _is_specific_query(query):
        query_tokens = [t for t in _tokenize(query) if t not in GENERIC_TOKENS]
        title_lower = title.lower()
        
        # 1. Nombre completo contiguo (ej: "luis olmedo", "juan tamariz")
        name_phrase = " ".join(query_tokens)
        
        # Función para verificar que el nombre aparece como AUTOR (no substring de otro nombre)
        # Requiere: precedido por separador claro ( -, |, :, (, [, {, "by ", "de ", "con ", etc.)
        # NO coincide si es precedido solo por espacio (parte de nombre compuesto: "josé luis olmedo")
        # NO coincide al inicio sin separador (eso lo maneja starts_with_name_and_sep)
        import re
        # name_as_word: precedido por separadores de título/autor
        name_pattern = r'([\-\–\—\(\[\{\|:]|by\s+|de\s+|con\s+|por\s+|feat\s+|ft\s+)' + re.escape(name_phrase) + r'(?=[\s\-\–\—\)\]\}\|\:,\.\)]|$)'
        has_full_name = bool(re.search(name_pattern, title_lower))
        
        # 2. Nombre al inicio del título CON separador claro ( -, :, |, –, — )
        #    "Luis Olmedo - ..." ✓, "Luis Olmedo: ..." ✓
        #    "Luis Olmedo habla..." ✗, "Luis Olmedo Jr -" ✗ (Jr es parte del nombre)
        starts_with_name_and_sep = bool(re.match(r'^' + re.escape(name_phrase) + r'\s*[-:|–—]', title_lower))
        
        # Si tiene prefijo de autoría (by/de/con/por/feat/ft) O empieza título con separador -> es autor
        name_as_author = has_full_name or starts_with_name_and_sep
        
        if name_as_author:
            # El nombre aparece como autor/protagonista -> relevante
            pass
        else:
            # El nombre NO aparece como autor -> exigir señal de magia fuerte
            has_core_magic = any(s in haystack for s in core_magic_signals)
            if not has_core_magic:
                return False

    return True


def _is_specific_query(query: str) -> bool:
    """True when query looks like a specific name/phrase rather than a generic technique term."""
    tokens = [t for t in _tokenize(query) if t not in GENERIC_TOKENS]
    if not tokens:
        return False
    # If any token maps to a known technique synonym, treat as technique query.
    for t in tokens:
        if t in SYNONYMS:
            return False
    return True


def build_query(query: str, lang: str) -> str:
    base = query.strip()
    # Para nombres/frases específicas, buscar tal cual para no perder resultados relevantes.
    if _is_specific_query(base):
        return base
    if lang == "en":
        return f"{query} card magic tutorial"
    return f"{query} magia cartomagia tutorial"


def search_youtube(query: str, lang: str = "es", max_results: int = 20, page: int = 1) -> tuple[List[VideoResult], bool]:
    """
    Busca en YouTube y sigue continuation tokens hasta alcanzar max_results.
    Si page > 1, salta a esa página (compatibilidad legacy).
    Retorna (videos, has_more).
    """
    requested_page = max(1, page)
    search_query = build_query(query, lang)
    hl = "en" if lang == "en" else "es"
    url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(search_query)}&hl={hl}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9" if lang == "en" else "es-ES,es;q=0.9,en;q=0.8",
    }
    try:
        r = requests.get(url, headers=headers, timeout=8)
        r.raise_for_status()
        match = re.search(r"var ytInitialData = (\{.*?\});</script>", r.text)
        if not match:
            match = re.search(r"var ytInitialData = (\{.*?\});", r.text)
        if not match:
            logger.warning("No se pudo extraer ytInitialData de YouTube")
            return [], False

        data = json.loads(match.group(1))
        api_key_m = re.search(r'"INNERTUBE_API_KEY":"([^"]+)"', r.text)
        api_key = api_key_m.group(1) if api_key_m else None
        if not api_key:
            logger.warning("No se pudo extraer INNERTUBE_API_KEY de YouTube")

        def _find_key(obj, key):
            out = []
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if k == key:
                        out.append(v)
                    out.extend(_find_key(v, key))
            elif isinstance(obj, list):
                for v in obj:
                    out.extend(_find_key(v, key))
            return out

        def _parse_video_renderers(renderers, results, all_candidates, seen_ids):
            for video in renderers:
                video_id = video.get("videoId")
                if not video_id:
                    continue
                url = f"https://www.youtube.com/watch?v={video_id}"
                if url in seen_ids:
                    continue
                seen_ids.add(url)

                title_runs = video.get("title", {}).get("runs", [])
                title = "".join(run.get("text", "") for run in title_runs).strip()
                if not title:
                    continue

                desc_runs = (
                    video.get("detailedMetadataSnippets", [{}])[0]
                    .get("snippetText", {})
                    .get("runs", [])
                    if video.get("detailedMetadataSnippets")
                    else []
                )
                snippet = "".join(run.get("text", "") for run in desc_runs).strip()
                if not snippet:
                    view_text = video.get("viewCountText", {}).get("simpleText", "")
                    owner_runs = video.get("ownerText", {}).get("runs", [])
                    owner = "".join(run.get("text", "") for run in owner_runs).strip()
                    snippet_parts = [p for p in [owner, view_text] if p]
                    snippet = " · ".join(snippet_parts) if snippet_parts else "Video en YouTube"

                duration = None
                length_text = video.get("lengthText", {})
                if isinstance(length_text, dict):
                    duration = length_text.get("simpleText") or (
                        (length_text.get("accessibility") or {}).get("accessibilityData", {}).get("label")
                    )
                if not duration:
                    badges = video.get("badges") or []
                    for b in badges:
                        label = ((b.get("metadataBadgeRenderer") or {}).get("label") or "").lower()
                        if "live" in label or "en directo" in label:
                            duration = "EN DIRECTO"
                            break
                if isinstance(duration, str) and ":" in duration:
                    duration = _norm_duration(duration)

                candidate = VideoResult(
                    title=title,
                    url=url,
                    snippet=snippet,
                    platform="YouTube",
                    thumbnail=f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
                    duration=duration,
                )
                all_candidates.append(candidate)
                if _is_relevant_video(query, title, snippet):
                    results.append(candidate)

        def _parse_shorts(data_obj, results, all_candidates, seen_ids):
            for sv in _find_key(data_obj, "shortsLockupViewModel"):
                try:
                    video_id = (((sv.get("onTap") or {}).get("innertubeCommand") or {}).get("reelWatchEndpoint") or {}).get("videoId")
                    if not video_id:
                        continue
                    url = f"https://www.youtube.com/watch?v={video_id}"
                    if url in seen_ids:
                        continue
                    seen_ids.add(url)
                    title = (((sv.get("overlayMetadata") or {}).get("primaryText") or {}).get("content") or "").strip()
                    if not title:
                        acc = (sv.get("accessibilityText") or "").strip()
                        title = acc.split(",")[0].strip() if acc else ""
                    if not title:
                        continue
                    snippet_parts = []
                    second = ((sv.get("overlayMetadata") or {}).get("secondRow") or {}).get("metadataParts") or []
                    for part in second:
                        txt = ((part or {}).get("text") or {}).get("content")
                        if txt:
                            snippet_parts.append(txt)
                    snippet = " · ".join(snippet_parts) if snippet_parts else "YouTube Short"
                    candidate = VideoResult(
                        title=title,
                        url=url,
                        snippet=snippet,
                        platform="YouTube",
                        thumbnail=f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
                        duration=None,
                    )
                    all_candidates.append(candidate)
                    if _is_relevant_video(query, title, snippet):
                        results.append(candidate)
                except Exception:
                    continue

        def _collect_page_from_data(data_obj, seen_ids: set):
            results: List[VideoResult] = []
            all_candidates: List[VideoResult] = []
            # regular videoRenderers
            renderers = _find_key(data_obj, "videoRenderer")
            _parse_video_renderers(renderers, results, all_candidates, seen_ids)
            # shorts
            _parse_shorts(data_obj, results, all_candidates, seen_ids)
            # continuation tokens - search multiple locations
            tokens = []
            for c in _find_key(data_obj, "continuationCommand"):
                t = c.get("token")
                if t and isinstance(t, str):
                    tokens.append(t)
            # fallback: also check "continuations" arrays
            for c in _find_key(data_obj, "continuations"):
                for item in c if isinstance(c, list) else [c]:
                    t = item.get("continuationCommand", {}).get("token") or item.get("token")
                    if t and isinstance(t, str):
                        tokens.append(t)
            return results, all_candidates, tokens

        # --- MODIFICACIÓN: acumular resultados de TODAS las páginas hasta max_results ---
        all_results: List[VideoResult] = []
        all_candidates: List[VideoResult] = []
        seen_ids_global: set = set()
        
        # page 1
        page_results, page_candidates, cont_tokens = _collect_page_from_data(data, seen_ids_global)
        all_results.extend(page_results)
        all_candidates.extend(page_candidates)
        
        # follow continuations until we have enough results OR run out of tokens
        token = cont_tokens[0] if cont_tokens else None
        final_tokens = cont_tokens
        max_pages = 2  # limit to 2 continuation pages (3 pages total) to fit Render 30s timeout
        
        while len(all_results) < max_results and token and api_key and max_pages > 0:
            try:
                body = {
                    "context": {"client": {"hl": hl, "gl": "US", "clientName": "WEB", "clientVersion": "2.20250312.04.00"}},
                    "continuation": token,
                }
                resp = requests.post(
                    f"https://www.youtube.com/youtubei/v1/search?key={api_key}",
                    headers={**headers, "Content-Type": "application/json"},
                    json=body,
                    timeout=5,  # reduced from 12s to fit Render 30s total limit
                )
                if resp.status_code != 200:
                    logger.warning(f"YouTube continuation returned {resp.status_code}")
                    break
                cont_data = resp.json()
                page_results, page_candidates, next_tokens = _collect_page_from_data(cont_data, seen_ids_global)
                logger.info(f"YouTube continuation page: {len(page_results)} new relevant results, total={len(all_results)+len(page_results)}")
                all_results.extend(page_results)
                all_candidates.extend(page_candidates)
                final_tokens = next_tokens
                token = next_tokens[0] if next_tokens else None
                max_pages -= 1
            except Exception as e:
                logger.warning(f"YouTube continuation error: {e}")
                break

        # Legacy: si page > 1, saltar a esa página (compatibilidad)
        if requested_page > 1:
            # recopilar hasta la página solicitada
            pass  # ya se recopilan todas arriba

        has_more = len(final_tokens) > 0

        if all_results:
            chosen = all_results
        elif _is_specific_query(query):
            chosen = []
        else:
            chosen = all_candidates
        return chosen[:max_results], has_more
    except Exception as e:
        logger.exception(f"Error buscando en YouTube: {e}")
        return [], False


def search_youtube_cached(query: str, lang: str = "es", max_results: int = 20, page: int = 1) -> tuple[List[VideoResult], bool]:
    """
    Wrapper con caché file-based (stale-while-revalidate) para search_youtube.
    Cache key incluye query, lang, max_results, page.
    """
    key = _cache_key(query, "youtube", lang, max_results)
    
    def _fetch():
        return search_youtube(query, lang=lang, max_results=max_results, page=page)
    
    return cached_search(key, _fetch, max_results, "youtube")


def _bilibili_query(query: str, lang: str) -> str:
    base = query.strip()
    # Para nombres/frases específicas, buscar tal cual (Bilibili indexa bien por nombre).
    if _is_specific_query(base):
        return base
    extra = []
    ql = base.lower()
    for key, syns in SYNONYMS.items():
        if key in ql:
            for s in syns:
                if s not in extra and s.lower() not in ql:
                    extra.append(s)
    extra_str = " ".join(extra[:3])
    if lang == "en":
        return f"{base} {extra_str} card magic tutorial sleight".strip()
    return f"{base} {extra_str} card magic tutorial cartomagia".strip()


def search_bilibili(query: str, lang: str = "es", limit: int = 20, page: int = 1) -> tuple[List[VideoResult], bool]:
    base = query.strip()
    search_query = _bilibili_query(base, lang)
    url = "https://api.bilibili.com/x/web-interface/search/type"
    params = {"search_type": "video", "keyword": search_query, "page": page, "pagesize": min(limit, 50)}
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.bilibili.com/",
        "Origin": "https://www.bilibili.com",
    }
    try:
        s = requests.Session()
        s.headers.update(headers)
        try:
            s.get("https://www.bilibili.com", timeout=8)
        except Exception:
            pass

        r = s.get(url, params=params, timeout=12)
        if r.status_code != 200:
            logger.warning(f"Bilibili status {r.status_code} para query={search_query}")
            return [], False
        data = r.json()
        items = ((data.get("data") or {}).get("result") or [])
        # Bilibili devuelve info de paginación en data.data (page, pagesize, numResults, numPages)
        page_data = (data.get("data") or {})
        total_count = page_data.get("numResults", 0) or page_data.get("count", 0)
        page_size = page_data.get("pagesize", 20) or page_data.get("ps", 20)
        has_more = (page * page_size) < total_count

        results: List[VideoResult] = []
        all_candidates: List[VideoResult] = []
        for v in items:
            title = clean_text(v.get("title", ""))
            arcurl = v.get("arcurl") or ""
            if not title or not arcurl:
                continue
            description = clean_text(v.get("description", ""))
            pic = v.get("pic") or ""
            if pic.startswith("//"):
                pic = "https:" + pic
            author = clean_text(v.get("author", ""))
            play = v.get("play")
            snippet_parts = []
            if author:
                snippet_parts.append(author)
            if play is not None:
                snippet_parts.append(f"{play} reproducciones")
            if description:
                snippet_parts.append(description[:140])
            snippet = " · ".join(snippet_parts) if snippet_parts else "Video en Bilibili"
            duration = v.get("duration")
            if isinstance(duration, (int, float)):
                # por si viene en segundos
                total = int(duration)
                h, rem = divmod(total, 3600)
                m, sec = divmod(rem, 60)
                duration = f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"
            elif not isinstance(duration, str):
                duration = None
            else:
                duration = _norm_duration(duration)

            candidate = VideoResult(
                title=title,
                url=arcurl,
                snippet=snippet,
                platform="Bilibili",
                thumbnail=pic or None,
                duration=duration,
            )
            all_candidates.append(candidate)
            if _is_relevant_video(base, title, description):
                results.append(candidate)

        # Si el filtro deja vacío (p.ej. títulos solo en chino), devolvemos candidatos.
        # Pero para búsquedas específicas (nombres propios), no devolvemos basura.
        if results:
            chosen = results
        elif _is_specific_query(base):
            chosen = []
        else:
            chosen = all_candidates
        return chosen[:limit], has_more
    except Exception as e:
        logger.exception(f"Error buscando en Bilibili: {e}")
        return [], False


def _english_variant(query: str) -> str:
    words = query.strip().split()
    out = []
    for w in words:
        key = w.lower()
        syns = SYNONYMS.get(key)
        if syns:
            pick = None
            for s in syns:
                if s.lower() != key:
                    pick = s
                    break
            out.append(pick or syns[0])
        else:
            out.append(w)
    return " ".join(out)


def _fix_mojibake(text: str) -> str:
    """Recupera o limpia títulos UTF-8 corruptos que llegan desde el proxy de Youku."""
    if not text:
        return text
    if "�" in text or "Ã" in text or "\x85" in text or "??" in text:
        try:
            repaired = text.encode("latin-1").decode("utf-8")
            if "�" not in repaired:
                return repaired
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
        # Los caracteres chinos irrecuperables se sustituyen por espacio para dejar la parte legible
        text = re.sub(r"(?:[\?\x85�]{2,}|[\x85�])", " ", text)
        text = re.sub(r"\s{2,}", " ", text).strip()
    return text


def _youku_video_url(video_id: str) -> str:
    if video_id.startswith("http"):
        return video_id
    return f"https://v.youku.com/v_show/id_{video_id}.html"


def search_youku(query: str, lang: str = "es", limit: int = 20, page: int = 1) -> tuple[List[VideoResult], bool]:
    # Youku: combinamos (1) API /api/search y (2) SSR __INITIAL_DATA__ de so.youku.com.
    # La API a veces omite resultados que sí aparecen en la búsqueda web (ej. algunos videos de Luis Olmedo).
    base = query.strip()
    # Generar variantes de consulta para capturar más resultados indexados en Youku
    # cuando la búsqueda por nombre exacto no es suficiente.
    candidates_q = [base]
    if _is_specific_query(base):
        # Para nombres específicos en Youku, añadir variantes temáticas.
        for suffix in ["纸牌", "硬币", "近景"]:
            candidates_q.append(f"{base} {suffix}")

    endpoints = [
        "https://search.youku.com/api/search",
        "https://so.youku.com/api/search",
    ]

    def _is_valid_youku_vid(vid) -> bool:
        """Valida un ID de vídeo de Youku (base64), descartando IDs numéricos de filtros."""
        if not isinstance(vid, str):
            return False
        if vid.lstrip('-').isdigit():
            return False
        if len(vid) < 10:
            return False
        return True

    def _make_candidate(video_id: str, title: str, snippet: str, thumb, duration) -> Optional[VideoResult]:
        title = _fix_mojibake(clean_text(title or ""))
        if not title or not video_id:
            return None
        video_url = f"https://v.youku.com/v_show/id_{video_id}.html"
        if isinstance(thumb, str) and thumb.startswith("//"):
            thumb = "https:" + thumb
        return VideoResult(
            title=title,
            url=video_url,
            snippet=snippet or "Video en Youku",
            platform="Youku",
            thumbnail=thumb if isinstance(thumb, str) and thumb.startswith("http") else None,
            duration=_norm_duration(duration) if isinstance(duration, str) else duration,
        )

    def _collect_from_initial_data(data: dict, results: List[VideoResult], fallback_candidates: List[VideoResult], seen_urls: set):
        def _walk(obj):
            if isinstance(obj, dict):
                vid = obj.get("videoId") or obj.get("id")
                title_dto = obj.get("titleDTO") or {}
                title = title_dto.get("displayName") or obj.get("title")
                if vid and isinstance(title, str) and title.strip() and _is_valid_youku_vid(vid):
                    video_url = f"https://v.youku.com/v_show/id_{vid}.html"
                    if video_url not in seen_urls:
                        seen_urls.add(video_url)
                        thumb = None
                        duration = None
                        poster = obj.get("posterDTO") or obj.get("screenShotDTO") or {}
                        if isinstance(poster, dict):
                            thumb = poster.get("vThumbUrl") or poster.get("thumbUrl") or poster.get("coverUrl")
                            duration = poster.get("rightBottomText") or poster.get("duration")
                        if not thumb:
                            thumb = obj.get("img") or obj.get("thumbUrl")
                        if not duration:
                            sec = obj.get("seconds") or obj.get("timeLength")
                            if isinstance(sec, (int, float)) and sec > 0:
                                mins = int(sec // 60); secs = int(sec % 60)
                                duration = f"{mins}:{secs:02d}"
                            elif isinstance(obj.get("duration"), str):
                                duration = obj.get("duration")
                        snippet_parts = []
                        for key in ("subTitle", "summary", "updateNotice", "userName"):
                            val = obj.get(key)
                            if isinstance(val, str) and clean_text(val):
                                snippet_parts.append(clean_text(val))
                        snippet = " · ".join(snippet_parts[:2]) if snippet_parts else "Video en Youku"
                        cand = _make_candidate(str(vid), title, snippet, thumb, duration)
                        if cand:
                            fallback_candidates.append(cand)
                            if _is_relevant_video(query, cand.title, cand.snippet):
                                results.append(cand)
                for v in obj.values():
                    _walk(v)
            elif isinstance(obj, list):
                for v in obj:
                    _walk(v)
        _walk(data)

    def _collect_ssr(sq: str) -> tuple[List[VideoResult], List[VideoResult], bool]:
        results: List[VideoResult] = []
        fallback_candidates: List[VideoResult] = []
        seen_urls = set()
        has_more = False
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "es-ES,es;q=0.9,en;q=0.8,zh-CN;q=0.7",
            "Referer": "https://so.youku.com/",
        }
        # Probar primero el endpoint de búsqueda web completa (más completo, trae videos que la API omite).
        for url in [
            f"https://so.youku.com/search/q_{urllib.parse.quote(sq)}?searchfrom=1",
            f"https://so.youku.com/search/q_{urllib.parse.quote(sq)}",
            f"https://so.youku.com/search_video/q_{urllib.parse.quote(sq)}",
        ]:
            try:
                r = requests.get(url, headers=headers, timeout=10)
                if r.status_code != 200:
                    continue
                m = re.search(r"window\.__INITIAL_DATA__\s*=\s*", r.text)
                if m:
                    st = m.end()
                    depth = 0
                    in_str = False
                    esc = False
                    en = None
                    for i in range(st, len(r.text)):
                        ch = r.text[i]
                        if in_str:
                            if esc:
                                esc = False
                            elif ch == "\\":
                                esc = True
                            elif ch == '"':
                                in_str = False
                        else:
                            if ch == '"':
                                in_str = True
                            elif ch == '{':
                                depth += 1
                            elif ch == '}':
                                depth -= 1
                                if depth == 0:
                                    en = i + 1
                                    break
                    if en:
                        data = json.loads(r.text[st:en])
                        _collect_from_initial_data(data, results, fallback_candidates, seen_urls)
                        # Check if SSR data has pagination info
                        def _check_pager(obj):
                            nonlocal has_more
                            if isinstance(obj, dict):
                                if "pager" in obj:
                                    pager = obj["pager"]
                                    if isinstance(pager, dict):
                                        cur = pager.get("curPage") or pager.get("page")
                                        total = pager.get("totalPage") or pager.get("pages")
                                        if cur and total and int(cur) < int(total):
                                            has_more = True
                                for v in obj.values():
                                    _check_pager(v)
                            elif isinstance(obj, list):
                                for v in obj:
                                    _check_pager(v)
                        _check_pager(data)

                # Fallback: extraer IDs de video directamente del HTML (por si __INITIAL_DATA__ falta o está bloqueado)
                if not results and not fallback_candidates:
                    # Buscar patrones de video id en el HTML crudo
                    raw_ids = re.findall(r'"videoId"\s*:\s*"([A-Za-z0-9=+/]{10,})"', r.text)
                    raw_titles = re.findall(r'"displayName"\s*:\s*"([^"]{2,120})"', r.text)
                    # Emparejar por orden aproximado
                    for idx, vid in enumerate(raw_ids):
                        if not _is_valid_youku_vid(vid):
                            continue
                        video_url = f"https://v.youku.com/v_show/id_{vid}.html"
                        if video_url in seen_urls:
                            continue
                        seen_urls.add(video_url)
                        title = clean_text(raw_titles[idx]) if idx < len(raw_titles) else f"Video Youku {vid[:8]}"
                        cand = _make_candidate(vid, title, "Video en Youku", None, None)
                        if cand:
                            fallback_candidates.append(cand)
                            if _is_relevant_video(sq, cand.title, cand.snippet):
                                results.append(cand)

                    # Último recurso: buscar enlaces v_show en el HTML
                    if not results and not fallback_candidates:
                        for vid in re.findall(r'v_show/id_([A-Za-z0-9=+/]{10,})', r.text):
                            if not _is_valid_youku_vid(vid):
                                continue
                            video_url = f"https://v.youku.com/v_show/id_{vid}.html"
                            if video_url in seen_urls:
                                continue
                            seen_urls.add(video_url)
                            cand = _make_candidate(vid, f"Resultado Youku: {sq}", "Video en Youku", None, None)
                            if cand:
                                fallback_candidates.append(cand)

                if results or fallback_candidates:
                    break
            except Exception:
                continue
        return results, fallback_candidates, has_more

    def _parse_api_data(data, out_r: List[VideoResult], out_f: List[VideoResult], local_seen: set) -> bool:
        """Extrae resultados de la respuesta JSON de la API de Youku. Devuelve si hay más páginas."""
        items = []
        if isinstance(data, dict):
            page_component_list = data.get("pageComponentList") or []
            if isinstance(page_component_list, list):
                for node in page_component_list:
                    common_data = (((node or {}).get("commonData") or {}))
                    comps = common_data.get("showComponentList") or []
                    if isinstance(comps, list):
                        for comp in comps:
                            comp_data = (comp or {}).get("data") or {}
                            if isinstance(comp_data, dict):
                                if comp_data.get("titleDTO") or comp_data.get("videoId"):
                                    items.append(comp_data)
                                for maybe_list_key in ("list", "videoList", "items"):
                                    ml = comp_data.get(maybe_list_key)
                                    if isinstance(ml, list):
                                        items.extend([x for x in ml if isinstance(x, dict)])
            for key in ("data", "videos", "items", "list"):
                val = data.get(key)
                if isinstance(val, list):
                    items.extend([x for x in val if isinstance(x, dict)])
                elif isinstance(val, dict):
                    for k2 in ("list", "videos", "items", "data"):
                        v2 = val.get(k2)
                        if isinstance(v2, list):
                            items.extend([x for x in v2 if isinstance(x, dict)])
        for item in items:
            title_dto = item.get("titleDTO") or {}
            title = clean_text(title_dto.get("displayName") or item.get("title") or "")
            if not title:
                continue
            video_id = item.get("videoId") or item.get("id") or ""
            if not video_id or not _is_valid_youku_vid(video_id):
                continue
            video_url = f"https://v.youku.com/v_show/id_{video_id}.html"
            if video_url in local_seen:
                continue
            local_seen.add(video_url)
            thumb = None
            poster = item.get("posterDTO") or {}
            if isinstance(poster, dict):
                thumb = poster.get("vThumbUrl") or poster.get("thumbUrl")
            if not thumb:
                thumb = item.get("img") or item.get("thumbUrl")
            if isinstance(thumb, str) and thumb.startswith("//"):
                thumb = "https:" + thumb
            duration = None
            seconds = item.get("seconds")
            if isinstance(seconds, (int, float)) and seconds > 0:
                mins = int(seconds // 60); secs = int(seconds % 60)
                duration = f"{mins}:{secs:02d}"
            elif isinstance(item.get("duration"), str):
                duration = item.get("duration")
            snippet_parts = []
            for key in ("subTitle", "summary", "updateNotice"):
                val = item.get(key)
                if isinstance(val, str) and clean_text(val):
                    snippet_parts.append(clean_text(val))
            snippet = " · ".join(snippet_parts) if snippet_parts else "Video en Youku"
            cand = VideoResult(title=title, url=video_url, snippet=snippet, platform="Youku", thumbnail=thumb if isinstance(thumb, str) and thumb.startswith("http") else None, duration=_norm_duration(duration))
            out_f.append(cand)
            if _is_relevant_video(query, title, snippet):
                out_r.append(cand)
        has_more = False
        if isinstance(data, dict):
            pager = data.get("pager") or data.get("page")
            if isinstance(pager, dict):
                cur = pager.get("curPage") or pager.get("page") or page
                total = pager.get("totalPage") or pager.get("pages") or pager.get("totalPages")
                if cur and total and int(cur) < int(total):
                    has_more = True
            elif data.get("more") is True or data.get("isEnd") == 0:
                has_more = True
        return has_more

    def _collect_api():
        out_r: List[VideoResult] = []
        out_f: List[VideoResult] = []
        local_seen = set()
        api_has_more = False
        s = requests.Session()
        s.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "application/json, text/plain, */*",
            "Referer": "https://so.youku.com/",
            "Origin": "https://so.youku.com",
        })
        try:
            s.get("https://so.youku.com/", timeout=3)
        except Exception:
            pass
        for ep in endpoints:
            try:
                r = s.get(ep, params={"keyword": base, "pg": page, "ob": "1"}, timeout=5)
                if r.status_code != 200:
                    continue
                data = r.json()
                if _parse_api_data(data, out_r, out_f, local_seen):
                    api_has_more = True
                if out_r or out_f:
                    break
            except Exception:
                continue
        return out_r, out_f, api_has_more

    def _collect_jina_html(sq: str) -> tuple[List[VideoResult], List[VideoResult]]:
        """Página de búsqueda de Youku vía lector externo r.jina.ai."""
        results: List[VideoResult] = []
        fallback: List[VideoResult] = []
        target = f"https://so.youku.com/search/q_{urllib.parse.quote(sq)}"
        r = requests.get(
            f"https://r.jina.ai/{target}",
            headers={"Accept": "text/plain", "X-Return-Format": "markdown"},
            timeout=18,
        )
        if r.status_code != 200:
            return results, fallback
        text = r.text
        # Bloques de resultado: miniatura, duración, título con enlace vid=
        pattern = re.compile(
            r"\[!\[Image[^\]]*\]\((https://vthumb\.ykimg\.com/[^)]+)\)\]\([^)]*\)\n+"
            r"(?:(\d{1,2}:\d{2})\n+)?"
            r"\[([^\]]+)\]\(https://v\.youku\.com/video\?&vid=([A-Za-z0-9=+/]{10,})[^)]*\)",
            re.MULTILINE,
        )
        seen: set = set()
        for m in pattern.finditer(text):
            thumb, dur, title, vid = m.group(1), m.group(2), m.group(3), m.group(4)
            if not _is_valid_youku_vid(vid):
                continue
            cand = _make_candidate(vid, title, "Video en Youku", thumb, dur)
            if not cand or cand.url in seen:
                continue
            seen.add(cand.url)
            fallback.append(cand)
            if _is_relevant_video(query, cand.title, cand.snippet):
                results.append(cand)
        # Si el patrón estricto no encaja, extraer al menos los enlaces con vid=
        if not fallback:
            for m in re.finditer(r"\[([^\]]+)\]\(https://v\.youku\.com/video\?&vid=([A-Za-z0-9=+/]{10,})", text):
                title, vid = m.group(1), m.group(2)
                if not _is_valid_youku_vid(vid):
                    continue
                cand = _make_candidate(vid, title, "Video en Youku", None, None)
                if cand and cand.url not in seen:
                    seen.add(cand.url)
                    fallback.append(cand)
                    if _is_relevant_video(query, cand.title, cand.snippet):
                        results.append(cand)
        return results, fallback

    def _collect_jina_api(sq: str) -> tuple[List[VideoResult], List[VideoResult]]:
        """API JSON de Youku a través del lector externo (devuelve más resultados que el HTML)."""
        results: List[VideoResult] = []
        fallback: List[VideoResult] = []
        try:
            target = f"https://search.youku.com/api/search?keyword={urllib.parse.quote(sq)}&pg={page}&ob=1"
            r = requests.get(
                f"https://r.jina.ai/{target}",
                headers={"Accept": "text/plain", "X-Return-Format": "text"},
                timeout=30,
            )
            if r.status_code != 200:
                return results, fallback
            raw = r.text.strip()
            if not raw.startswith("{"):
                pos = raw.find("{")
                if pos != -1:
                    raw = raw[pos:]
            data = json.loads(raw)
            seen: set = set()
            _parse_api_data(data, results, fallback, seen)
            # Extracción directa de pares videoId/título del JSON crudo (robusta a cambios de estructura).
            if not fallback:
                pairs = re.findall(
                    r'"videoId"\s*:\s*"([A-Za-z0-9=+/]{10,})"(.{0,800}?)"displayName"\s*:\s*"([^"]{2,200})"',
                    raw,
                    re.S,
                )
                for vid, between, title in pairs:
                    if not _is_valid_youku_vid(vid):
                        continue
                    url = f"https://v.youku.com/v_show/id_{vid}.html"
                    if url in seen:
                        continue
                    seen.add(url)
                    thumb_m = re.search(r'"(?:vThumbUrl|thumbUrl|coverUrl)"\s*:\s*"(https?:[^"]+|//[^"]+)"', between)
                    thumb = thumb_m.group(1) if thumb_m else None
                    if isinstance(thumb, str) and thumb.startswith("//"):
                        thumb = "https:" + thumb
                    cand = _make_candidate(vid, title, "Video en Youku", thumb, None)
                    if cand:
                        fallback.append(cand)
                        if _is_relevant_video(query, cand.title, cand.snippet):
                            results.append(cand)
        except Exception as e:
            logger.warning(f"Fallo API Youku vía lector externo: {e}")
        return results, fallback

    def _collect_jina(sq: str) -> tuple[List[VideoResult], List[VideoResult]]:
        """Vía alternativa: lector externo r.jina.ai, que sí puede consultar Youku
        incluso cuando la IP del servidor (Render) está bloqueada por Youku."""
        results: List[VideoResult] = []
        fallback: List[VideoResult] = []
        # HTML primero (incluye miniaturas y duración), luego API JSON (más resultados).
        try:
            r_html, f_html = _collect_jina_html(sq)
            results.extend(r_html)
            fallback.extend(f_html)
        except Exception as e:
            logger.warning(f"Fallo HTML Youku vía lector externo: {e}")
        try:
            r_api, f_api = _collect_jina_api(sq)
            seen = {c.url for c in fallback}
            for c in f_api:
                if c.url not in seen:
                    seen.add(c.url)
                    fallback.append(c)
                    if _is_relevant_video(query, c.title, c.snippet):
                        results.append(c)
        except Exception as e:
            logger.warning(f"Fallo API Youku vía lector externo: {e}")
        return results, fallback

    # Ejecutar SSR, API y lector externo en paralelo para reducir tiempo total de espera.
    ssr_results, ssr_fallback, ssr_has_more = [], [], False
    api_results, api_fallback, api_has_more = [], [], False
    jina_results, jina_fallback = [], []
    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=3) as ex:
            fut_ssr = ex.submit(_collect_ssr, base)
            fut_api = ex.submit(_collect_api)
            fut_jina = ex.submit(_collect_jina, base)
            try:
                ssr_results, ssr_fallback, ssr_has_more = fut_ssr.result(timeout=10)
            except Exception:
                ssr_results, ssr_fallback, ssr_has_more = [], [], False
            try:
                api_results, api_fallback, api_has_more = fut_api.result(timeout=8)
            except Exception:
                api_results, api_fallback, api_has_more = [], [], False
            try:
                jina_results, jina_fallback = fut_jina.result(timeout=40)
            except Exception:
                jina_results, jina_fallback = [], []
    except Exception:
        # fallback secuencial: primero SSR, luego API, luego lector externo
        try:
            ssr_results, ssr_fallback, ssr_has_more = _collect_ssr(base)
        except Exception:
            pass
        if not ssr_results and not ssr_fallback:
            jina_results, jina_fallback = _collect_jina(base)

    # Acumular todos los candidatos únicos, priorizando SSR y lector externo (más completos).
    all_candidates: List[VideoResult] = []
    seen_urls: set = set()
    for cand in (ssr_results + ssr_fallback + jina_results + jina_fallback + api_results + api_fallback):
        if cand.url in seen_urls:
            continue
        seen_urls.add(cand.url)
        all_candidates.append(cand)

    # has_more: true si cualquiera de las fuentes indica que hay más páginas
    has_more = ssr_has_more or api_has_more

    # Para consultas de técnicas conocidas (como "doble lift", "empalme", etc.),
    # NO completamos con resultados irrelevantes - mejor mostrar pocos pero relevantes.
    is_technique_query = _is_known_technique_query(query)

    # Devolver hasta `limit` resultados, aplicando filtro de relevancia primero.
    final: List[VideoResult] = []
    for c in all_candidates:
        if _is_relevant_video(query, c.title, c.snippet):
            final.append(c)
        if len(final) >= limit:
            break
    # Solo completar con candidatos no relevantes si NO es una consulta de técnica conocida.
    # Para técnicas, preferimos mostrar solo resultados relevantes (aunque sean pocos).
    if len(final) < limit and not is_technique_query:
        for c in all_candidates:
            if c not in final:
                final.append(c)
            if len(final) >= limit:
                break
    return final, has_more


@app.get("/api/search", response_model=MagicSearchResponse)
def search(
    query: str = Query(..., min_length=2),
    platform: Literal["all", "all_fast", "youtube", "bilibili", "youku"] = "all",
    lang: Literal["es", "en"] = "es",
    page: int = Query(1, ge=1),
    no_pagination: bool = Query(False),
):
    logger.info(f"Búsqueda recibida: query={query} platform={platform} lang={lang} page={page} no_pagination={no_pagination}")
    
    # Si no hay paginación, usar límites más altos
    if no_pagination:
        page_size = 100  # Límite máximo total
        per_platform = 25 if platform in ("all", "all_fast") else 50
    else:
        page_size = 20
        per_platform = 5 if platform in ("all", "all_fast") else 20
    
    videos: List[VideoResult] = []
    platform_has_more: dict[str, bool] = {}

    if platform == "all":
        # mezclar plataformas (5 por plataforma para completar 20, o 25 para 100 total)
        for fn, plat_name in [
            (lambda q, lang, limit, page: search_youtube_cached(q, lang=lang, max_results=limit, page=page), "youtube"),
            (search_bilibili, "bilibili"),
            (search_youku, "youku"),
        ]:
            try:
                plat_videos, plat_has_more = fn(query, lang=lang, limit=per_platform, page=page)
                videos.extend(plat_videos)
                platform_has_more[plat_name] = plat_has_more
            except Exception as e:
                logger.warning(f"Fallo buscando en {plat_name}: {e}")
    elif platform == "all_fast":
        # Todas menos Youku (para carga progresiva en frontend).
        for fn, plat_name in [
            (lambda q, lang, limit, page: search_youtube_cached(q, lang=lang, max_results=limit, page=page), "youtube"),
            (search_bilibili, "bilibili"),
        ]:
            try:
                plat_videos, plat_has_more = fn(query, lang=lang, limit=per_platform, page=page)
                videos.extend(plat_videos)
                platform_has_more[plat_name] = plat_has_more
            except Exception as e:
                logger.warning(f"Fallo buscando en {plat_name}: {e}")
    elif platform == "youtube":
        videos, platform_has_more["youtube"] = search_youtube_cached(query, lang=lang, max_results=per_platform, page=page)
    elif platform == "bilibili":
        videos, platform_has_more["bilibili"] = search_bilibili(query, lang=lang, limit=per_platform, page=page)
    elif platform == "youku":
        videos, platform_has_more["youku"] = search_youku(query, lang=lang, limit=per_platform, page=page)

    # has_more: true si la plataforma correspondiente indica que hay más páginas
    has_more = False
    if platform in ("all", "all_fast"):
        has_more = any(platform_has_more.get(p, False) for p in platform_has_more)
        videos = videos[:page_size]
    else:
        has_more = platform_has_more.get(platform, False)
    
    # Si no hay paginación, forzar has_more = False para que el frontend no muestre controles
    if no_pagination:
        has_more = False

    return MagicSearchResponse(
        query=query,
        platform="all" if platform == "all_fast" else platform,
        lang=lang,
        page=page,
        per_platform=page_size,
        videos=videos,
        has_more=has_more,
    )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
