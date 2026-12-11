"""
Opcionális 5 perces grafikon képelemző modul (Gemini Vision / google-genai).
A PDF-ből pontosan kinyert szintekkel és szabályokkal együtt elemzi a feltöltött chartot.
Automatikus újrapróbálkozással (503 / 429) és tartalékmodell-átváltással.
"""
from __future__ import annotations

import io
import time
from dataclasses import dataclass, field
from typing import List, Optional, Tuple
from PIL import Image
from parser import ParsedPlaybook
from evaluator import EvaluationResult


DEFAULT_MODELS = [
    "gemini-3.8-flash",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
]

_SKIP_MODEL_TOKENS = (
    "embedding",
    "aqa",
    "imagen",
    "veo",
    "tts",
    "audio",
    "live",
    "robotics",
    "computer-use",
    "learnlm",
)


@dataclass
class ChartAnalysisResult:
    text: str
    model_used: str
    used_fallback: bool = False
    attempts: List[str] = field(default_factory=list)


def _model_sort_key(name: str) -> Tuple[int, str]:
    """A gyors, stabil flash modelleket helyezi előre, majd a pro és lite variánsokat."""
    low = name.lower()
    if "flash-lite" in low:
        tier = 2
    elif "flash" in low and "exp" not in low:
        tier = 0
    elif "pro" in low and "exp" not in low:
        tier = 1
    else:
        tier = 3
    return (tier, name)


def list_available_models(api_key: str) -> List[str]:
    """Lekéri a megadott API kulccsal ténylegesen elérhető Gemini modelleket."""
    if not api_key or not api_key.strip():
        return DEFAULT_MODELS.copy()
    try:
        from google import genai

        client = genai.Client(api_key=api_key.strip())
        found: List[str] = []
        for m in client.models.list():
            name = getattr(m, "name", "") or ""
            short = name.replace("models/", "")
            actions = getattr(m, "supported_actions", None) or []
            if "gemini" in short.lower() and (not actions or "generateContent" in actions):
                if any(skip in short.lower() for skip in _SKIP_MODEL_TOKENS):
                    continue
                found.append(short)
        if not found:
            return DEFAULT_MODELS.copy()
        # Legújabb verziószám előre, de flash/pro prioritással
        unique_desc = sorted(set(found), reverse=True)
        unique_desc.sort(key=lambda m: _model_sort_key(m)[0])
        return unique_desc
    except Exception:
        return DEFAULT_MODELS.copy()


def _classify_api_error(exc: Exception) -> str:
    """
    Osztályozza a Gemini API hibát:
    - 'auth': hibás/tiltott API kulcs (nem érdemes újrapróbálni)
    - 'not_found': nem létező vagy kivezetett modell (azonnali váltás tartalékmodellre)
    - 'transient': 503 túlterhelés, 429 limit, timeout (rövid várakozás + retry, majd fallback)
    - 'other': egyéb hiba
    """
    msg = str(exc).lower()
    if any(tok in msg for tok in ("401", "403", "api_key_invalid", "api key not valid", "permission_denied", "unauthenticated")):
        return "auth"
    if any(tok in msg for tok in ("404", "not_found", "is not found", "no longer available")):
        return "not_found"
    if any(tok in msg for tok in ("503", "unavailable", "high demand", "overloaded", "429", "resource_exhausted", "rate limit", "deadline", "timed out", "timeout", "500", "internal")):
        return "transient"
    return "other"


def _build_chart_prompt(
    parsed: ParsedPlaybook,
    ev: EvaluationResult,
    chart_instrument: str,
    user_note: str,
) -> str:
    levels_lines = []
    for lv in ev.levels_enriched:
        levels_lines.append(
            f"- SPX {lv['SPX']} / ES {lv['ES']} | {lv['Szerep']} | "
            f"Mai GEX: {lv['Mai GEX (nyers)']} | Térkép: {lv['Térkép GEX']} | {lv['Jelzések']}"
        )

    pb_lines = []
    for ep in ev.playbooks:
        pb = ep.playbook
        pb_lines.append(
            f"- {pb.code} ({pb.direction}, Pont: {ep.score}/100, Státusz: {ep.status}): {pb.name} | "
            f"Trigger ES: {ep.trigger_es_str} | Cél ES: {ep.targets_es_str} | "
            f"Érvénytelenítés: {pb.invalidation_text} (ES: {ep.inv_es_str})"
        )

    return f"""Te egy profi S&P 500 (SPX / ES / MES) opciós GEX és orderflow kereskedési elemző asszisztens vagy.
A felhasználó feltöltött egy 5 perces gyertyagrafikont ({chart_instrument} instrumentumról).
A mai OD Playbook pontos, géppel kinyert adatai:

- Dátum & szekció: {parsed.date} | {parsed.section_num}. szekció ({parsed.section_et} ET / {ev.section_hu} HU)
- Pillanatkép SPX ár: {parsed.snapshot_price} | Jelenlegi referencia SPX: {ev.current_spx} | ES–SPX spread: {ev.es_spread:+.1f} pont
- Tartomány: {parsed.weak_spot} (weak spot) – {parsed.ceiling} (ceiling)
- Rezsim: Mai nettó GEX {parsed.today_net_gex} ({parsed.today_regime}) | Térkép nettó {parsed.map_net_gex} ({parsed.map_regime})
- Bias: {parsed.market_picture.get('Bias', 'nincs adat')}

Kulcsszintek (SPX és átszámított ES):
{chr(10).join(levels_lines)}

Aktív A–D Playbook ötletek:
{chr(10).join(pb_lines)}

Felhasználó megjegyzése: {user_note or 'nincs'}

FELADATOD (magyarul, tömören, mobilon is könnyen olvashatóan):
1. **Hol jár a chart most?** Olvasd le a képről a közelítő aktuális árat és az utolsó 3–5 gyertya zárásának viszonyát a legközelebbi {chart_instrument} playbook-szintekhez. (Ha a tengely nehezen olvasható, jelezd őszintén!)
2. **Gyertyaszerkezet és saját jelek:** Elemezd a kanócokat, elutasításokat, lendületet, és ha látszik a képen Volume Profile, Footprint, Delta, VWAP vagy Orderflow jelzés, vesd össze a playbook 3. megerősítési feltételével.
3. **Playbook ítélet (A–D):** Melyik playbook a legaktuálisabb most, van-e érvénytelenedési veszély (3 egymást követő 5p zárás a rossz oldalon + 3 pontos szabály), és mi az a konkrét 1–2 dolog, amit a következő 15 percben figyelni kell?
4. **Kockázati jelzés:** Ha a kép ellentmond a playbook szintjeinek vagy gyorsító zónában van az ár, emeld ki külön.

Fontos: ne adj befektetési tanácsot vagy pozícióméretet, feltételes forgatókönyvekben beszélj."""


def analyze_chart_with_fallback(
    api_key: str,
    image_bytes: bytes,
    parsed: ParsedPlaybook,
    ev: EvaluationResult,
    chart_instrument: str = "ES",
    user_note: str = "",
    model_name: str = "gemini-3.8-flash",
    fallback_models: Optional[List[str]] = None,
    max_retries_per_model: int = 2,
    auto_discover_fallbacks: bool = True,
    max_models_to_try: int = 4,
    retry_delays: Tuple[float, ...] = (2.0, 4.0),
) -> ChartAnalysisResult:
    """
    Képelemzés automatikus újrapróbálkozással (503/429 esetén) és tartalékmodell-átváltással.
    """
    if not api_key or not api_key.strip():
        raise ValueError("Hiányzik a Gemini API kulcs.")

    from google import genai

    img = Image.open(io.BytesIO(image_bytes))
    prompt = _build_chart_prompt(parsed, ev, chart_instrument, user_note)
    client = genai.Client(api_key=api_key.strip())

    primary = model_name.strip() or DEFAULT_MODELS[0]
    candidates: List[str] = [primary]
    for m in (fallback_models or []) + DEFAULT_MODELS:
        m_clean = (m or "").strip()
        if m_clean and m_clean not in candidates:
            candidates.append(m_clean)

    attempts_log: List[str] = []
    last_exc: Optional[Exception] = None
    discovered_extra = False
    tried_count = 0
    idx = 0

    while idx < len(candidates) and tried_count < max_models_to_try:
        current_model = candidates[idx]
        idx += 1
        tried_count += 1

        for attempt_no in range(1, max(1, max_retries_per_model) + 1):
            try:
                resp = client.models.generate_content(
                    model=current_model,
                    contents=[prompt, img],
                )
                text = resp.text or "Nem érkezett szöveges válasz a modelltől."
                return ChartAnalysisResult(
                    text=text,
                    model_used=current_model,
                    used_fallback=(current_model != primary),
                    attempts=attempts_log,
                )
            except Exception as exc:
                last_exc = exc
                kind = _classify_api_error(exc)
                attempts_log.append(f"{current_model} ({attempt_no}. próba): {kind}")

                if kind == "auth":
                    raise RuntimeError(
                        f"Hibás vagy nem jogosult Gemini API kulcs ({exc}). Ellenőrizd a kulcsot a Beállításokban vagy a Streamlit Secrets-ben."
                    ) from exc

                if kind == "not_found":
                    # Nem létező modellnél nem ismétlünk, rögtön ugrunk a következőre
                    break

                if kind == "transient" and attempt_no < max_retries_per_model:
                    delay = retry_delays[min(attempt_no - 1, len(retry_delays) - 1)]
                    time.sleep(delay)
                    continue

                # Ha kifogytak a próbálkozások ezen a modellen, jön a következő tartalékmodell
                break

        # Ha minden előre ismert modell elbukott, egyszer lekérjük a kulcshoz ténylegesen elérhető modelleket
        if idx >= len(candidates) and auto_discover_fallbacks and not discovered_extra and tried_count < max_models_to_try:
            discovered_extra = True
            for live_m in list_available_models(api_key):
                if live_m not in candidates:
                    candidates.append(live_m)

    summary = " -> ".join(attempts_log)
    raise RuntimeError(
        f"Minden kipróbált Gemini modell sikertelen volt (átmeneti túlterhelés vagy nem elérhető modell). "
        f"Próbálkozások: [{summary}]. Utolsó hiba: {last_exc}"
    ) from last_exc


def analyze_chart_with_gemini(
    api_key: str,
    image_bytes: bytes,
    parsed: ParsedPlaybook,
    ev: EvaluationResult,
    chart_instrument: str = "ES",
    user_note: str = "",
    model_name: str = "gemini-3.8-flash",
    fallback_models: Optional[List[str]] = None,
) -> str:
    """Visszafelé kompatibilis wrapper: szöveges választ ad vissza, automatikus fallbackkel."""
    res = analyze_chart_with_fallback(
        api_key=api_key,
        image_bytes=image_bytes,
        parsed=parsed,
        ev=ev,
        chart_instrument=chart_instrument,
        user_note=user_note,
        model_name=model_name,
        fallback_models=fallback_models,
    )
    return res.text
