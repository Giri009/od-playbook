"""
Opcionális 5 perces grafikon képelemző modul (Gemini Vision / google-genai).
A PDF-ből pontosan kinyert szintekkel és szabályokkal együtt elemzi a feltöltött chartot.
"""
from __future__ import annotations

import io
from typing import List
from PIL import Image
from parser import ParsedPlaybook
from evaluator import EvaluationResult


DEFAULT_MODELS = [
    "gemini-3.8-flash",
    "gemini-2.5-flash",
    "gemini-3.8-pro",
]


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
                # Kizárjuk a nem képelemző/speciális modelleket
                if any(skip in short.lower() for skip in ("embedding", "aqa", "imagen", "veo", "tts")):
                    continue
                found.append(short)
        if not found:
            return DEFAULT_MODELS.copy()
        # A legújabb flash / pro modellek kerüljenek előre
        found = sorted(set(found), reverse=True)
        return found
    except Exception:
        return DEFAULT_MODELS.copy()


def analyze_chart_with_gemini(
    api_key: str,
    image_bytes: bytes,
    parsed: ParsedPlaybook,
    ev: EvaluationResult,
    chart_instrument: str = "ES",
    user_note: str = "",
    model_name: str = "gemini-3.8-flash",
) -> str:
    if not api_key or not api_key.strip():
        raise ValueError("Hiányzik a Gemini API kulcs.")

    from google import genai

    img = Image.open(io.BytesIO(image_bytes))

    # Tömör, pontos kontextus a PDF-ből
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

    prompt = f"""Te egy profi S&P 500 (SPX / ES / MES) opciós GEX és orderflow kereskedési elemző asszisztens vagy.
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

    client = genai.Client(api_key=api_key.strip())
    resp = client.models.generate_content(
        model=model_name.strip(),
        contents=[prompt, img],
    )
    return resp.text or "Nem érkezett szöveges válasz a modelltől."
