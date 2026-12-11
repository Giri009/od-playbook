"""
OD Playbook Kiértékelő Web App (Mobilbarát Streamlit felület)
Futtatás helyben: streamlit run app.py
Ingyenes felhős futtatás: Streamlit Community Cloud (GitHub repóból)
"""
from __future__ import annotations

import io
import os
import re
from pathlib import Path
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from parser import parse_playbook_pdf
from evaluator import evaluate_playbook
from market_data import fetch_live_spx_es
from chart_ai import analyze_chart_with_fallback, list_available_models, DEFAULT_MODELS

st.set_page_config(
    page_title="OD Playbook Kiértékelő",
    page_icon="📊",
    layout="centered",
    initial_sidebar_state="collapsed",
)

# Mobilbarát, letisztult sötét kereskedési kártya-stílus
st.markdown(
    """
    <style>
    .block-container { padding-top: 1.2rem; padding-bottom: 2.5rem; max-width: 860px; }
    .pb-card {
        border: 1px solid rgba(148, 163, 184, 0.25);
        border-radius: 12px;
        padding: 14px 16px;
        margin-bottom: 12px;
        background: rgba(30, 41, 59, 0.45);
    }
    .pb-header { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
    .badge {
        display: inline-block;
        padding: 3px 9px;
        border-radius: 999px;
        font-size: 0.78rem;
        font-weight: 700;
        letter-spacing: 0.02em;
    }
    .b-green  { background: rgba(16,185,129,0.22); color: #34d399; border: 1px solid rgba(16,185,129,0.45); }
    .b-blue   { background: rgba(59,130,246,0.22); color: #60a5fa; border: 1px solid rgba(59,130,246,0.45); }
    .b-amber  { background: rgba(245,158,11,0.22); color: #fbbf24; border: 1px solid rgba(245,158,11,0.45); }
    .b-red    { background: rgba(239,68,68,0.22);  color: #f87171; border: 1px solid rgba(239,68,68,0.45); }
    .b-gray   { background: rgba(148,163,184,0.18); color: #cbd5e1; border: 1px solid rgba(148,163,184,0.35); }
    .b-long   { background: rgba(16,185,129,0.18); color: #6ee7b7; }
    .b-short  { background: rgba(239,68,68,0.18);  color: #fca5a5; }
    .mini-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(145px, 1fr));
        gap: 8px;
        margin-top: 10px;
        margin-bottom: 8px;
    }
    .mini-box {
        background: rgba(15, 23, 42, 0.55);
        border-radius: 8px;
        padding: 8px 10px;
        font-size: 0.85rem;
    }
    .mini-label { color: #94a3b8; font-size: 0.72rem; text-transform: uppercase; }
    .mini-val { font-weight: 700; font-size: 0.95rem; margin-top: 2px; }
    </style>
    """,
    unsafe_allow_html=True,
)

st.title("📊 OD Playbook Kiértékelő")
st.caption("SPX / ES opciós GEX playbook feldolgozó · 5 perces szabályfigyelő · Chart AI")


_APP_DIR = Path(__file__).resolve().parent
_SECRETS_PATH = _APP_DIR / ".streamlit" / "secrets.toml"


def _load_saved_api_key() -> str:
    """Betölti a mentett Gemini API kulcsot helyi secrets.toml-ból, Streamlit Secrets-ből vagy környezeti változóból."""
    if _SECRETS_PATH.exists():
        try:
            content = _SECRETS_PATH.read_text(encoding="utf-8")
            m = re.search(r'^\s*GEMINI_API_KEY\s*=\s*["\']([^"\']+)["\']', content, re.MULTILINE)
            if m:
                return m.group(1).strip()
        except OSError:
            pass
    try:
        val = st.secrets.get("GEMINI_API_KEY", "")
        if val:
            return str(val).strip()
    except Exception:
        pass
    return os.getenv("GEMINI_API_KEY", "").strip()


def _save_local_api_key(api_key: str) -> None:
    """Elmenti a Gemini API kulcsot a helyi .streamlit/secrets.toml fájlba, hogy ne kelljen újra beírni."""
    clean_key = api_key.strip().replace('"', '\\"')
    _SECRETS_PATH.parent.mkdir(parents=True, exist_ok=True)
    new_line = f'GEMINI_API_KEY = "{clean_key}"'

    if _SECRETS_PATH.exists():
        content = _SECRETS_PATH.read_text(encoding="utf-8")
        if re.search(r'^\s*GEMINI_API_KEY\s*=', content, re.MULTILINE):
            content = re.sub(r'^\s*GEMINI_API_KEY\s*=.*$', new_line, content, flags=re.MULTILINE)
        else:
            content = content.rstrip() + ("\n" if content.strip() else "") + new_line + "\n"
    else:
        content = new_line + "\n"

    _SECRETS_PATH.write_text(content, encoding="utf-8")

    # Biztonsági .gitignore frissítés, hogy Git-tel véletlenül se kerüljön fel GitHubra
    gitignore_path = _APP_DIR / ".gitignore"
    ignore_entry = ".streamlit/secrets.toml"
    try:
        if gitignore_path.exists():
            gi = gitignore_path.read_text(encoding="utf-8")
            if ignore_entry not in gi:
                gitignore_path.write_text(gi.rstrip() + "\n" + ignore_entry + "\n", encoding="utf-8")
        else:
            gitignore_path.write_text(ignore_entry + "\n__pycache__/\n*.pyc\n", encoding="utf-8")
    except OSError:
        pass

# ---- Oldalsáv beállítások ----
with st.sidebar:
    st.header("⚙️ Beállítások")
    hu_offset = st.selectbox("Időeltolódás (ET → HU)", options=[6, 5], index=0, help="Alapértelmezett +6 óra (átállás idején 2 hétig +5).")
    default_api_key = _load_saved_api_key()

    gemini_key = st.text_input(
        "Gemini API kulcs (opcionális – Chart AI-hoz)",
        value=default_api_key,
        type="password",
        help="Illeszd be egyszer, majd kattints a Mentés gombra, hogy ne kelljen újra beírnod.",
    )
    if gemini_key.strip():
        if st.button("💾 Kulcs mentése", use_container_width=True):
            try:
                _save_local_api_key(gemini_key)
                st.success("✅ Elmentve! Legközelebb már magától betölti.")
            except OSError:
                st.info("Felhős futtatásnál a Streamlit Cloud → Settings → Secrets részben mentsd el.")
    if "gemini_models" not in st.session_state:
        st.session_state.gemini_models = DEFAULT_MODELS.copy()

    if gemini_key and st.button("🔄 Elérhető modellek frissítése", use_container_width=True):
        with st.spinner("Modellek lekérdezése..."):
            st.session_state.gemini_models = list_available_models(gemini_key)

    gemini_model = st.selectbox(
        "Gemini modell",
        options=st.session_state.gemini_models,
        index=0,
    )
    custom_model = st.text_input(
        "Vagy egyedi modellnév (opcionális)",
        value="",
        placeholder="pl. gemini-3.8-flash",
        help="Ha ide beírsz egy modellnevet, ezt fogja használni a fenti lista helyett.",
    )
    if custom_model.strip():
        gemini_model = custom_model.strip()

    auto_fallback_ai = st.checkbox(
        "🛡️ Automatikus újrapróbálkozás és tartalékmodell",
        value=True,
        help="Ha a kiválasztott modell túlterhelt (503) vagy nem elérhető (404), a program magától újrapróbálkozik, majd átvált egy másik működő Gemini modellre.",
    )


def _render_live_playbook_translation(parsed, ev) -> None:
    """Közérthető, élő 'magyarra fordítás' az aktuálisan feltöltött PDF adatai alapján."""
    st.subheader("🧭 Mit jelent a MOSTANI riport egyszerű magyarul?")
    st.caption("Ez a blokk automatikusan lefordítja a jelenleg betöltött PDF számait közérthető nyelvre.")

    bullets = []

    # 1. GEX rezsim magyarázat
    t_gex = parsed.today_net_gex
    m_gex = parsed.map_net_gex
    if t_gex is not None and m_gex is not None:
        if t_gex > 0 and m_gex > 0:
            bullets.append(
                f"🟢 **Nyugodtabb, szinttartó piac (Pozitív Gamma):** Mind a mai lejárat ({t_gex:+.2f}), mind a teljes térkép ({m_gex:+.2f}) pozitív. "
                "Ilyenkor az opciós árjegyzők (dealerek) jellemzően fékezik a nagy kilengéseket: a támaszok és ellenállások jobban fognak, a visszapattanások/visszafordulások megbízhatóbbak."
            )
        elif t_gex < 0 and m_gex < 0:
            bullets.append(
                f"🔴 **Gyorsuló, csapkodó piac (Negatív Gamma):** Mind a mai ({t_gex:+.2f}), mind a térkép nettó GEX ({m_gex:+.2f}) negatív. "
                "Ilyenkor az elmozdulások felerősödhetnek, hirtelen kitörések és mélyebb leszúrások jöhetnek — szigorúbban kell várni az 5 perces megerősítésre!"
            )
        else:
            bullets.append(
                f"🟡 **Vegyes / átmeneti GEX-kép:** A mai lejárat ({t_gex:+.2f}) és a nagyobb opciós térkép ({m_gex:+.2f}) ellentétes előjelű. "
                "Gyakori a csapkodás vagy a napközbeni karakterváltás: egyik irányba fék, a másikba gyorsító működhet."
            )
    elif t_gex is not None:
        mood = "pozitív (fékező, szinttartó)" if t_gex >= 0 else "negatív (gyorsuló, volatilis)"
        bullets.append(f"**Mai nettó GEX ({t_gex:+.2f}):** A rövid távú opciós egyensúly jelenleg **{mood}**.")

    # 2. Hol jár az ár a tartományon belül?
    if parsed.weak_spot and parsed.ceiling and ev.current_spx:
        lo, hi, px = parsed.weak_spot, parsed.ceiling, ev.current_spx
        span = max(1.0, hi - lo)
        if px > hi:
            pos_desc = f"a felső plafon (**Ceiling {int(hi)}**) FÖLÖTT jár (+{px - hi:.1f} ponttal) — kinyílt fölfelé a tér, vagy túlnyúlt az emelkedés."
        elif px < lo:
            pos_desc = f"az alsó töréspont (**Weak spot {int(lo)}**) ALATT jár ({px - lo:.1f} ponttal) — fokozott esési/gyorsulási kockázat!"
        else:
            pct = (px - lo) / span * 100.0
            zone_word = "az alsó harmadban (közelebb a támasz/weak spot oldalhoz)" if pct < 35 else ("a felső harmadban (közelebb a ceiling/ellenállás oldalhoz)" if pct > 65 else "a tartomány közepén")
            pos_desc = f"a kijelölt napi sávon (**{int(lo)} – {int(hi)}**) belül, annak **{pct:.0f}%-ánál** ({zone_word}) áll."
        sig_note = f" A piac nagyjából **±{parsed.daily_1sigma:.0f} pont** napi mozgást (1σ) áraz." if parsed.daily_1sigma else ""
        es_part = f" / ES {ev.current_es:.1f}" if ev.current_es is not None else ""
        bullets.append(f"📍 **Aktuális elhelyezkedés:** Az SPX ({px:.1f}{es_part}) {pos_desc}{sig_note}")

    # 3. Legaktuálisabb playbook
    if ev.playbooks:
        top = ev.playbooks[0]
        pb = top.playbook
        bullets.append(
            f"🎯 **1. számú figyelt forgatókönyv:** **{pb.code} ({pb.direction}) – {pb.name}** "
            f"(Pontszám: **{top.score}/100**, státusz: **{top.status}**). "
            f"Figyelt belépési zóna (ES): **{top.trigger_es_str}**, célár (ES): **{top.targets_es_str}**, érvénytelenítés (ES): **{top.inv_es_str}**."
        )

    # 4. Különleges / figyelendő szintek a mai térképen
    specials = []
    for lv in parsed.levels:
        tags = []
        if lv.strongest_hold:
            tags.append("legerősebb fal (hold)")
        if lv.role == "accelerator":
            tags.append("gyorsító zóna")
        if lv.sign_flipped:
            tags.append("előjelet váltott")
        if lv.is_cap:
            tags.append("Cap (felső korlát)")
        if tags:
            sp = getattr(ev, "es_spread", 0.0) or 0.0
            es_label = f"{int(lv.low + sp)}" if lv.low == lv.high else f"{int(lv.low + sp)}–{int(lv.high + sp)}"
            specials.append(f"SPX {lv.strike_label} (ES {es_label}): {', '.join(tags)}")
    if specials:
        bullets.append("⚠️ **Kiemelt szintek a mai térképen:** " + " · ".join(specials[:5]))

    if bullets:
        with st.container(border=True):
            for b in bullets:
                st.markdown(f"- {b}")


def _render_static_guide_sections() -> None:
    """Részletes, kezdőbarát magyarázat a program minden adatához, táblázatához és fogalmához."""

    with st.expander("1️⃣ Felső sáv és az „Élő ár / Spread” panel (SPX, ES, 1σ, Nettó GEX)", expanded=True):
        st.markdown(
            """
| Fogalom / Mező | Mit jelent egyszerűen? | Mire figyelj a gyakorlatban? |
| :--- | :--- | :--- |
| **Szekció & Idő (ET → HU)** | A napi OD riport több idősávban (szekcióban) frissül New York-i (ET) idő szerint. A program automatikusan átszámolja magyar időre (+6 óra, átálláskor +5). | Mindig a legfrissebb szekció PDF-jét töltsd fel; a jobb felső mutató mutatja, mikor jön a következő riport. |
| **SPX vs. ES és a Spread** | A PDF szintjei az **SPX** (cash index) árain vannak megadva, míg a legtöbben **ES / MES** határidős kontraktuson kereskednek. A kettő különbsége az **ES − SPX spread** (pl. `+45` pont). | A program ezt a spreadet hozzáadja minden SPX szinthez, így rögtön látod a saját chartodra való ES számokat. Gyors mozgásnál a Yahoo ES adata ~10 percet késhet, ezért a spreadet érdemes egyszer pontosan beírni a saját platformodról! |
| **Pillanatkép ár vs. Élő ár (Drift)** | A riport készítésekor rögzített SPX ár, és az azóta történt elmozdulás (+/- pont). | Ha a riport óta az ár már 15–20+ pontot elment, a régi távolságok megváltoztak — ezt mutatja a program élőben. |
| **Tartomány (`Weak spot` – `Ceiling`)** | A nap fő „játéksávja”: a **Weak spot** az alsó gyenge pont (alatta felgyorsulhat az esés), a **Ceiling** a felső plafon (ahol jellemzően megáll vagy lelassul az emelkedés). | A két érték között általában rendezettebb a kereskedés; ha kilép belőle az ár, nagyobb mozgásra készülj. |
| **Napi 1σ (1 szigma)** | Az opciók árazásából számolt várható napi kilengés (± pont). | Statisztikailag a kereskedési napok kb. 68%-ában ezen a tartományon belül marad a mozgás. Ha a piac már elment 1σ-t egy irányba, óvatosabban érdemes üldözni a trendet. |
| **Mai nettó GEX vs. Térkép nettó GEX** | A **GEX** (Gamma Exposure) megmutatja, hogyan fedeznek az opciós árjegyzők (dealerek). A **Mai** csak az aznapi (0DTE) opciók hatása, a **Térkép** a több lejárat összképe. | **Pozitív (+) GEX:** „fék” a piacon — lassabb, oldalazóbb mozgás, a szintek jobban tartanak.<br>**Negatív (−) GEX:** „gázpedál” — nagyobb kilengések, gyorsabb trendek és kitörések. |
            """
        )

    with st.expander("2️⃣ A „🎯 Playbookok” fül: kártyák, 0–100 pontszám és a 3×5 perces szabály", expanded=False):
        st.markdown(
            """
A **Playbookok (A, B, C, D)** előre megtervezett *„ha ez történik → akkor erre figyelj”* forgatókönyvek. **Nem kötelező belépési jelzések**, hanem térkép ahhoz, hogy ne kapkodj!

#### Mit jelentenek a kártya dobozai?
| Elem | Magyarázat |
| :--- | :--- |
| **A / B / C / D · LONG / SHORT** | A forgatókönyv betűjele és iránya (`LONG` = emelkedésre, `SHORT` = esésre építő ötlet). |
| **Státusz-címke** | Megmutatja, hol tart az ár a tervhez képest: **ZÓNÁBAN** (épp a trigger szinten vagyunk), **KÖZEL** (pár pontra tőle), **VÁRAKOZÓ** (még messzebb), **ÉRVÉNYTELEN / VESZÉLY** (az 5p zárások a rossz oldalra mentek). |
| **Pontszám (`0–100`)** | Automatikus erősségi rangsor: **🟢 ERŐS (70+)**, **🟡 KÖZEPES (45–69)**, **🟠 GYENGE (<45)**. Figyelembe veszi a trigger közelségét, a piaci biast, a célárig lévő szabad teret, a szint erejét, és pontot von le bizonytalan jelzéseknél vagy érvénytelenítési veszély esetén. |
| **Trigger (SPX / ES)** | Az a pontos ár vagy ársáv, ahol a forgatókönyv egyáltalán életbe léphet. |
| **Távolság / Tér** | Hány pontra van most az ár a triggertől, illetve mennyi szabad út (**Tér**) van az első célárig. Ha a tér túl kicsi (pl. csak 5–8 pont), általában nem éri meg kockáztatni. |
| **Célár (SPX / ES)** | A következő nagyobb opciós szint, ahol az ár várhatóan megtorpanhat (részprofit / célzóna). |
| **Érvénytelenítés (ES)** | Az a vonal, amelyen túl a forgatókönyv már **nem érvényes**. |

---

#### ⏱️ A 3×5 perces szabály + 3 pontos szabály (példával)
Egyetlen kanóc (gyors leszúrás, majd visszahúzás) még **nem** törte el a szintet. A playbook szabályrendszere ezért gyertyazárásokhoz köti az érvénytelenítést:
1. Akkor sérül / érvénytelenedik egy szint, ha **3 egymást követő 5 perces gyertya** zár a rossz oldalon, **ÉS**
2. legalább egy gyertya **3+ ponttal** túlmegy a szinten (vagy a kártyán jelzett konkrét érvénytelenítési szinten).

> **Példa:** Egy LONG visszapattanás érvénytelenítése `SPX 7150 alatt`. Ha az ár leszúr `7146`-ig, de az 5 perces gyertya `7151`-en zár → **még él a szint**. Ha viszont három egymást követő 5 perces gyertya `7149`, `7148`, `7146` értéken zár (3 zárás alatta, és van közte 3+ pontos túllépés) → **a forgatókönyv érvénytelenedett, nem erőltetjük!**

#### ✅ A 3. megerősítési feltétel és a 🚨 Veszélyjelző
* **3. megerősítés:** A playbook megmondja a **hol** (szint) és **mikor** (5p zárás) választ, de a belépéshez mindig nézd meg a saját grafikonodat is (Volume Profile POC/VAL/VAH, Footprint elnyelés/imbalance, Delta, VWAP, gyertya-elutasítás).
* **🚨 Veszélyjelző (piros / sárga sávok):** A program automatikusan jelez, ha a riport óta túl sokat mozdult az ár, gyorsító zóna közelébe értünk, vagy ellentmondás van a mai és a térkép GEX között.
            """
        )

    with st.expander("3️⃣ A „📊 Szintek & Létra” fül: grafikon, oszlopok, jelzések és az Ügyfelek jelentése", expanded=False):
        st.markdown(
            """
#### Mit mutat a GEX Létra grafikon?
* 🟩 **Zöld oszlop (pozitív GEX):** „Tapadós / fékező fal”. Az ár itt gyakran lelassul, megáll, oldalaz vagy visszapattan (támasz / ellenállás). Minél hosszabb a zöld oszlop, annál erősebb a fal.
* 🟥 **Piros oszlop (negatív GEX):** „Csúszós / gyorsító zóna”. Ha az ár ide ér és áttöri, a dealer-fedezés rásegíthet az irányra, így gyorsabb, lendületesebb elmozdulás jöhet.
* 🟨 **Sárga szaggatott vonal:** Az aktuális SPX (és zárójelben ES) ár helyzete a szintekhez képest.

---

#### A szinttábla oszlopainak jelentése
| Oszlop | Mit látsz benne? |
| :--- | :--- |
| **SPX / ES** | A konkrét opciós strike szint (vagy sáv) cash indexben és átszámítva határidős ES-re. |
| **Szerep** | A szint várható viselkedése (lásd lent a szerepek listáját). |
| **Táv (élő pt)** | Hány pontra van a szint a jelenlegi ártól (`+` = az ár fölött, `−` = az ár alatt). |
| **Mai GEX (nyers)** | Az aznapi lejáratú opciók gamma-ereje ($M / pont). Ha zárójelben van egy második szám (pl. `(10:25: +3,20)`), az az élő napközbeni változást mutatja. |
| **Térkép GEX** | A több lejárat együttes gamma-ereje ezen a szinten. Ha a **Mai** és a **Térkép** is nagy és azonos előjelű, az különösen megbízható szint! |
| **Jelzések** | Fontos figyelmeztetések és minősítések a szintről (lásd lent). |
| **Ügyfelek** | Hogyan pozicionáltak a piaci szereplők (ügyfelek) ezen a szinten — lásd lent! |

#### Szerepek és Jelzések szótára
* **Támasz / Ellenállás:** Olyan fal, ahonnan esélyesebb a megállás vagy visszafordulás.
* **Gyorsító (Accelerator):** Negatív GEX zóna — áttöréskor felgyorsíthatja a mozgást.
* **Weak spot / Ceiling:** A napi sáv alsó töréspontja és felső plafonja.
* **Cap / Fölötte cap X:** Olyan erős felső call-fal, amely fölé nehezen jut tovább az ár (lekorlátozza a long célárakat).
* **Legerősebb hold:** A nap legmasszívabb gamma-fala, amely statisztikailag a leginkább képes megfogni az árat.
* **Kisebb bizalommal:** Gyengébb vagy kevésbé egyértelmű opciós adat áll a szint mögött — érdemes szigorúbb megerősítést várni.
* **Előjelet váltott:** A szint karaktere megfordult az előző szekció óta (pl. fékező támaszból gyorsító lett, vagy fordítva).
* **Két kiolvasás eltér:** Különböző opciós modellek/nézetek eltérően értékelik a szintet → fokozott óvatosság.
* **Nem kicsi küszöb (tábla alján):** Az a minimum GEX-érték, ami fölött egy szint már valódi piaci súllyal bír, nem csak háttérzaj.

#### 👥 Mit jelent az „Ügyfelek” oszlop? (Call / Put eladva vs. véve)
Az opciós piacon a nagy árjegyzők (dealerek) mindig a lakossági/intézményi ügyfelek **ellenoldalán** állnak:
* **„… callt / putot ELADTAK”** → Az ügyfelek eladtak, tehát a dealerek **vettek** opciót → **Pozitív Gamma** → a dealerek az ár ellenében fedeznek → **FÉK / TÁMASZ / ELLENÁLLÁS** hatás.
* **„… callt / putot VETTEK”** → Az ügyfelek vettek, tehát a dealerek **eladtak** opciót → **Negatív Gamma** → a dealerek az ár irányába kénytelenek fedezni → **GYORSÍTÓ / KITÖRÉS** hatás.
            """
        )

    with st.expander("4️⃣ A „📸 5p Chart AI” és a „📈 Változások & Stat” fülek magyarázata", expanded=False):
        st.markdown(
            """
#### 📸 5p Chart AI fül
* A feltöltött 5 perces grafikonképet a program **összekapcsolja a PDF pontos szintjeivel és szabályaival**, majd elküldi a Gemini képelemzőnek.
* **Tipp a pontosabb elemzéshez:** Ne a teljes asztalt és mind a 4 ablakot fotózd le, hanem vágd ki (`Win + Shift + S`) a fő 5 perces chartot (és opcionálisan a Footprint / Delta panelt), hogy a jobb oldali ártengely élesen olvasható legyen!
* **🛡️ Automatikus védelem (503 / 404 ellen):** Ha a bal oldalon be van kapcsolva az automatikus újrapróbálkozás és tartalékmodell, túlterhelés (`503`) esetén a program magától vár pár másodpercet, újrapróbálja, és ha továbbra is foglalt, átvált egy másik működő Gemini modellre.

---

#### 📈 Változások & Stat fül
* **Mi változott az előző szekció óta?** Röviden összefoglalja, mely szintek erősödtek meg, gyengültek el, vagy merre tolódott a piac az előző riport óta.
* **Piaci kép táblázat sorai:**
  * **Állapot:** Milyen karakterű a piac (pl. egyensúlyi, trendelő, csapkodó).
  * **Hol áll az ár / Hogyan:** A kulcsszintekhez viszonyított helyzet és a mozgás szerkezete.
  * **Bias:** Az opciós képből adódó alapvető irányultság (long / short / semleges).
  * **Vol (Volatilitás / IV):** A beárazott félelem/kilengés iránya. Emelkedő volatilitás gyakran lefelé nyomja az SPX-et, csökkenő volatilitás inkább nyugtatja és emelkedésnek kedvez.
  * **Charm:** Az idő múlásával automatikusan jelentkező opciós delta-fedezési áramlás (pl. pozitív charm enyhe, folyamatos vételi hátszelet adhat, különösen délután).
  * **Flow:** A friss opciós kötések iránya (merre nyitnak épp új pozíciókat a szereplők).
* **Visszanézés tábla & CSV export:** Megmutatja, hogyan teljesítettek az *előző szekció* playbookjai (`AKTIVÁLÓDOTT`, `ÉRVÉNYTELENEDETT`, `FOLYAMATBAN` stb.). A **CSV letöltés** gombbal Excelbe/Google Sheetsbe gyűjtheted a napi eredményeket saját statisztikához.
            """
        )

    with st.expander("5️⃣ ✅ 2 perces napi használati rutin (Checklist)", expanded=False):
        st.markdown(
            """
1. **PDF feltöltése:** Új szekció érkezésekor töltsd fel a friss OD Playbook PDF-et.
2. **Élő ár és ES spread ellenőrzése:** Kattints a **🔄 Friss SPX / ES lehúzása** gombra, majd ellenőrizd a saját platformodon az `ES − SPX` különbséget (ha eltér a ~10 perces Yahoo-késés miatt, írd be kézzel pontosan!).
3. **Veszélyjelző + Top Playbook:** A **🎯 Playbookok** fülön nézd meg a piros/sárga figyelmeztetéseket és az 1–2 legmagasabb pontszámú forgatókönyvet.
4. **ES szintek felrajzolása:** A **📊 Szintek & Létra** fülről jelöld be a chartodon a legközelebbi `ES` támasz, ellenállás, `weak spot`, `ceiling` és `gyorsító` zónákat.
5. **Megerősítés belépés előtt:** Ha az ár a trigger zónába ér, várd meg az 5 perces gyertyazárást + a saját orderflow/footprint jeledet — ha bizonytalan vagy, dobj be egy kivágott 5p screenshotot a **📸 5p Chart AI** fülre második véleménynek!
            """
        )

# ---- 1. PDF Feltöltés ----
uploaded_pdf = st.file_uploader(
    "📄 Töltsd fel a friss OD Playbook PDF-et",
    type=["pdf"],
    help="Telefonon a Discordból mentett vagy megosztott PDF-et válaszd ki.",
)

if not uploaded_pdf:
    st.info("⬆️ Tölts fel egy **OD sorozat playbook PDF**-et a kezdéshez. Feltöltés után automatikusan kiolvassa a szinteket, az A–D playbookokat, átszámolja ES-re, és rangsorolja a legaktuálisabb ötleteket.")
    st.markdown("---")
    st.subheader("📖 Útmutató & Fogalomtár")
    st.caption("PDF feltöltése nélkül is átnézheted az alapfogalmakat; feltöltés után pedig a **📖 Útmutató** fülön a napi riport konkrét számait is lefordítja magyarra a program.")
    _render_static_guide_sections()
    st.stop()

pdf_bytes = uploaded_pdf.getvalue()
parsed = parse_playbook_pdf(pdf_bytes)

if not parsed.levels and not parsed.playbooks:
    st.error("Nem sikerült felismerni az OD playbook szerkezetét ebben a PDF-ben. Ellenőrizd, hogy a megfelelő riportot töltötted-e fel.")
    st.stop()

# ---- 2. Élő ár / SPX–ES spread panel ----
with st.expander("⚡ Élő ár, ES spread és 5 perces zárások", expanded=True):
    col_btn, col_info = st.columns([1.2, 2.2])
    if "live_snap" not in st.session_state:
        st.session_state.live_snap = None

    with col_btn:
        if st.button("🔄 Friss SPX / ES lehúzása", use_container_width=True):
            with st.spinner("5 perces adatok lekérése..."):
                st.session_state.live_snap = fetch_live_spx_es()

    snap = st.session_state.live_snap
    with col_info:
        if snap and snap.ok:
            st.success(
                f"Frissítve ({snap.last_bar_time_hu} HU): SPX **{snap.spx_price}**"
                + (f" · ES **{snap.es_price}** (spread **{snap.spread:+.1f}**)" if snap.es_price else "")
            )
        elif snap and snap.error:
            st.warning(snap.error)
        else:
            st.caption(
                f"Riport pillanatkép: **{parsed.snapshot_price}**"
                + (f" · Riport élő megjegyzés ({parsed.drift_live_time_et} ET): **{parsed.drift_live_price}**" if parsed.drift_live_price else "")
            )

    c1, c2, c3 = st.columns(3)
    default_spx = (
        snap.spx_price
        if (snap and snap.ok and snap.spx_price)
        else (parsed.drift_live_price or parsed.snapshot_price or 0.0)
    )
    default_spread = snap.spread if (snap and snap.ok and snap.spread is not None) else 0.0

    with c1:
        current_spx = st.number_input(
            "Aktuális SPX ár",
            value=float(default_spx),
            step=0.5,
            format="%.1f",
            help="Felülírhatod kézzel bármikor, ha pontosabb élő árad van.",
        )
    with c2:
        es_spread = st.number_input(
            "ES − SPX spread (pt)",
            value=float(default_spread),
            step=0.5,
            format="%.1f",
            help="Add meg az ES és SPX közötti pontkülönbséget (pl. +45.0), és minden szint ES-ben is megjelenik.",
        )
    with c3:
        st.metric("Számolt ES ár", f"{current_spx + es_spread:.1f}")

    # 5 perces zárások (automatikus vagy kézi 3 érték)
    auto_closes = snap.closes_5m_spx if (snap and snap.ok) else []
    manual_closes_str = st.text_input(
        "Utolsó 5 perces SPX zárások (opcionális kézi felülírás, vesszővel – pl. 7164, 7159, 7156)",
        value="",
        help="Ha üresen hagyod és lehúztad a Yahoo Finance adatot, az automatikus 5p gyertyákat használja a 3×5p szabályhoz.",
    )
    closes_5m = auto_closes
    if manual_closes_str.strip():
        try:
            closes_5m = [
                float(x.strip().replace(",", "."))
                for x in manual_closes_str.split(",")
                if x.strip()
            ]
        except ValueError:
            st.error("A kézi 5 perces zárásoknál csak számokat adj meg vesszővel elválasztva (pl. 7164.5, 7159, 7156.2).")

# ---- Kiértékelés futtatása ----
ev = evaluate_playbook(
    parsed=parsed,
    current_spx=current_spx,
    es_spread=es_spread,
    closes_5m=closes_5m,
    hu_offset=hu_offset,
)

# ---- Felső összefoglaló metrikák ----
st.markdown(
    f"### {parsed.date} · {parsed.section_num}. szekció "
    f"(`{parsed.section_et} ET` / **`{ev.section_hu} HU`**) — {parsed.section_title}"
)

m1, m2, m3, m4 = st.columns(4)
m1.metric(
    "SPX (vs pillanatkép)",
    f"{ev.current_spx:.1f}" if ev.current_spx else "—",
    f"{ev.price_drift_from_snapshot:+.1f} pt" if ev.price_drift_from_snapshot is not None else None,
)
m2.metric(
    "Tartomány (SPX)",
    f"{int(parsed.weak_spot)}–{int(parsed.ceiling)}" if (parsed.weak_spot and parsed.ceiling) else "—",
    f"1σ: {parsed.daily_1sigma} pt" if parsed.daily_1sigma else None,
)
m3.metric(
    "Mai / Térkép GEX",
    f"{parsed.today_net_gex:+.2f}" if parsed.today_net_gex is not None else "—",
    f"Térkép: {parsed.map_net_gex:+.2f}" if parsed.map_net_gex is not None else None,
)
m4.metric(
    "Következő riport",
    f"{ev.next_report_hu} HU" if ev.next_report_hu else "—",
    f"{parsed.next_report_et} ET" if parsed.next_report_et else None,
)

# ---- Fő fülek ----
tab1, tab2, tab3, tab4, tab5 = st.tabs(
    ["🎯 Playbookok", "📊 Szintek & Létra", "📸 5p Chart AI", "📈 Változások & Stat", "📖 Útmutató"]
)

# ================= TAB 1: PLAYBOOKOK & VESZÉLYJELZŐ =================
with tab1:
    if ev.alerts:
        st.subheader("🚨 Veszélyjelző")
        for al in ev.alerts:
            if al.severity == "HIGH":
                st.error(f"**{al.title}** — {al.detail}")
            elif al.severity == "MEDIUM":
                st.warning(f"**{al.title}** — {al.detail}")
            else:
                st.info(f"**{al.title}** — {al.detail}")

    st.subheader("🎯 Rangsorolt A–D Playbookok")
    if ev.active_zone_note:
        st.caption(f"Aktuális pozíció: **{ev.active_zone_note}** · Bias: **{parsed.market_picture.get('Bias', '—')[:90]}**")

    for ep in ev.playbooks:
        pb = ep.playbook
        b_status = f"b-{ep.status_color}"
        b_dir = "b-long" if pb.direction == "LONG" else ("b-short" if pb.direction == "SHORT" else "b-gray")
        tier_emoji = "🟢" if ep.tier == "ERŐS" else ("🟡" if ep.tier == "KÖZEPES" else "🟠")
        dist_str = "ZÓNÁBAN (0 pt)" if ep.distance_pts == 0 else (f"{ep.distance_pts:+.1f} pt" if ep.distance_pts is not None else "—")
        room_str = f"~{ep.room_to_target_pts:.0f} pt" if ep.room_to_target_pts is not None else "—"

        trig_spx = (
            f"{int(pb.trigger_low)}"
            if (pb.trigger_low and pb.trigger_low == pb.trigger_high)
            else (f"{int(pb.trigger_low)}–{int(pb.trigger_high)}" if (pb.trigger_low and pb.trigger_high) else "—")
        )
        tgt_spx = ", ".join(str(int(t)) for t in pb.targets) if pb.targets else "—"

        st.markdown(
            f"""
            <div class="pb-card">
                <div class="pb-header">
                    <div>
                        <span class="badge {b_dir}">{pb.code} · {pb.direction}</span>
                        <strong style="margin-left:6px; font-size:1.02rem;">{pb.name}</strong>
                    </div>
                    <div>
                        <span class="badge {b_status}">{ep.status}</span>
                        <span class="badge b-gray" style="margin-left:4px;">{tier_emoji} {ep.score}/100 ({ep.tier})</span>
                    </div>
                </div>
                <div class="mini-grid">
                    <div class="mini-box">
                        <div class="mini-label">Trigger (SPX / ES)</div>
                        <div class="mini-val">{trig_spx} / {ep.trigger_es_str}</div>
                    </div>
                    <div class="mini-box">
                        <div class="mini-label">Távolság / Tér</div>
                        <div class="mini-val">{dist_str} · Tér: {room_str}</div>
                    </div>
                    <div class="mini-box">
                        <div class="mini-label">Célár (SPX / ES)</div>
                        <div class="mini-val">{tgt_spx} / {ep.targets_es_str}</div>
                    </div>
                    <div class="mini-box">
                        <div class="mini-label">Érvénytelenítés (ES)</div>
                        <div class="mini-val">{ep.inv_es_str}</div>
                    </div>
                </div>
                <div style="font-size:0.86rem; color:#cbd5e1; margin-top:4px;">
                    <b>5p szabály:</b> {ep.rule_5m_note}
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        with st.expander(f"Részletek & pontozás ({pb.code})"):
            st.markdown(f"**Ha…** {pb.condition_ha}")
            st.markdown(f"**Megerősítés:** {pb.confirmation}")
            st.markdown(f"**Következő szint:** {pb.next_level_text}")
            st.markdown(f"**Érvénytelen, ha…** {pb.invalidation_text}")
            st.markdown(f"**Módosítók:** {pb.modifiers}")
            if ep.reasons:
                st.markdown("**Erősségek:**")
                for r in ep.reasons:
                    st.markdown(f"- ✅ {r}")
            if ep.hazards:
                st.markdown("**Kockázatok / Figyelmeztetések:**")
                for h in ep.hazards:
                    st.markdown(f"- ⚠️ {h}")

# ================= TAB 2: SZINTEK & VIZUÁLIS LÉTRA =================
with tab2:
    st.subheader("📊 GEX Létra (SPX szintek & aktuális ár)")

    df_lvl = pd.DataFrame(ev.levels_enriched)
    if not df_lvl.empty:
        # Plotly vízszintes GEX oszlopdiagram az aktuális ár vonalával
        plot_df = df_lvl.dropna(subset=["Mai GEX"]).sort_values("mid_spx")
        colors = ["#10b981" if v >= 0 else "#ef4444" for v in plot_df["Mai GEX"]]

        fig = go.Figure()
        fig.add_trace(
            go.Bar(
                y=plot_df["mid_spx"],
                x=plot_df["Mai GEX"],
                orientation="h",
                marker_color=colors,
                text=[f"{s} ({v:+.2f})" for s, v in zip(plot_df["SPX"], plot_df["Mai GEX"])],
                textposition="outside",
                hovertemplate="<b>SPX %{y}</b><br>Mai GEX: %{x:+.2f} M/pt<extra></extra>",
            )
        )
        if ev.current_spx is not None:
            fig.add_hline(
                y=ev.current_spx,
                line_dash="dash",
                line_color="#fbbf24",
                line_width=2,
                annotation_text=f"Aktuális SPX {ev.current_spx:.1f} (ES {ev.current_es:.1f})",
                annotation_position="top left",
            )
        fig.update_layout(
            height=480,
            margin=dict(l=10, r=40, t=20, b=20),
            xaxis_title="Mai GEX ($M / pt)",
            yaxis_title="SPX Strike",
            template="plotly_dark",
            showlegend=False,
        )
        st.plotly_chart(fig, use_container_width=True)

        st.subheader("Teljes szinttábla (SPX + ES)")
        show_cols = ["SPX", "ES", "Szerep", "Táv (élő pt)", "Mai GEX (nyers)", "Térkép GEX", "Jelzések", "Ügyfelek"]
        st.dataframe(df_lvl[show_cols], use_container_width=True, hide_index=True)

        if parsed.thresholds_note:
            st.caption(parsed.thresholds_note)

# ================= TAB 3: 5 PERCES CHART AI ELEMZÉS =================
with tab3:
    st.subheader("📸 5 perces grafikon AI kiértékelés")
    st.caption("Dobj be egy 5 perces screenshotot (akár Volume Profile / orderflow jelzéssel), és a rendszer a pontos PDF-szintekkel összevetve elemzi.")

    chart_img = st.file_uploader("Grafikon kép feltöltése (PNG / JPG / WEBP)", type=["png", "jpg", "jpeg", "webp"])
    c_inst, c_note = st.columns([1, 2])
    with c_inst:
        chart_instrument = st.radio("Mit mutat a chart?", options=["ES", "SPX"], horizontal=True)
    with c_note:
        user_note = st.text_input("Saját megjegyzés (opcionális)", placeholder="pl. Itt van egy POC 7165-nél...")

    if chart_img:
        st.image(chart_img, caption="Feltöltött 5 perces grafikon", use_container_width=True)
        if st.button("🤖 Chart kiértékelése a Playbookkal", type="primary", use_container_width=True):
            if not gemini_key:
                st.error("Add meg a Gemini API kulcsot a bal oldali menüben (⚙️ Beállítások), vagy mentsd el a Streamlit Secrets-be `GEMINI_API_KEY` néven.")
            else:
                with st.spinner("5 perces gyertyaszerkezet és playbook-szintek összevetése (túlterhelésnél automatikus újrapróbálkozással)..."):
                    try:
                        ai_res = analyze_chart_with_fallback(
                            api_key=gemini_key,
                            image_bytes=chart_img.getvalue(),
                            parsed=parsed,
                            ev=ev,
                            chart_instrument=chart_instrument,
                            user_note=user_note,
                            model_name=gemini_model,
                            fallback_models=st.session_state.gemini_models if auto_fallback_ai else [],
                            max_retries_per_model=2 if auto_fallback_ai else 1,
                            auto_discover_fallbacks=auto_fallback_ai,
                            max_models_to_try=4 if auto_fallback_ai else 1,
                        )
                        if ai_res.used_fallback:
                            st.info(
                                f"🛡️ A kiválasztott modell (`{gemini_model}`) átmenetileg túlterhelt vagy nem elérhető volt, "
                                f"ezért automatikusan átváltottam erre a tartalékmodellre: **`{ai_res.model_used}`**."
                            )
                        else:
                            st.caption(f"✅ Elemzés modellje: `{ai_res.model_used}`")
                        st.markdown(ai_res.text)
                    except Exception as exc:
                        st.error(f"Hiba az AI elemzés során: {exc}")

# ================= TAB 4: VÁLTOZÁSOK, PIACI KÉP & VISSZANÉZÉS =================
with tab4:
    st.subheader("🔄 Mi változott az előző szekció óta?")
    if parsed.changes:
        for ch in parsed.changes:
            st.markdown(f"- {ch}")
    else:
        st.caption("Nem szerepel változás-blokk ebben a szekcióban.")

    st.subheader("🧭 Piaci kép (4. fejezet)")
    for k, v in parsed.market_picture.items():
        st.markdown(f"**{k}:** {v}")

    st.subheader("📜 Visszanézés (előző szekció eredményei)")
    if parsed.reviews:
        df_rev = pd.DataFrame(
            [
                {
                    "Dátum": parsed.date,
                    "Szekció": parsed.section_num,
                    "Idő (HU)": ev.section_hu,
                    "PB": r.pb,
                    "Címke": r.cimke,
                    "Mit mondott": r.mit_mondott,
                    "Mi történt": r.mi_tortent,
                    "Vol/Flow": r.vol_flow,
                }
                for r in parsed.reviews
            ]
        )
        st.dataframe(df_rev[["PB", "Címke", "Mit mondott", "Mi történt"]], use_container_width=True, hide_index=True)

        csv_buf = df_rev.to_csv(index=False).encode("utf-8-sig")
        st.download_button(
            "⬇️ Visszanézés exportálása CSV-be (statisztikához)",
            data=csv_buf,
            file_name=f"od_visszanezes_{parsed.date}_szekcio{parsed.section_num}.csv",
            mime="text/csv",
            use_container_width=True,
        )
    else:
        st.caption("Nincs visszanézés tábla ebben a szekcióban.")

    if snap and snap.ok and snap.bars_preview:
        with st.expander("🕒 Lehúzott 5 perces SPX gyertyák"):
            st.dataframe(pd.DataFrame(snap.bars_preview), use_container_width=True, hide_index=True)

# ================= TAB 5: RÉSZLETES ÚTMUTATÓ & MAGYARÁZAT =================
with tab5:
    _render_live_playbook_translation(parsed, ev)
    st.markdown("---")
    st.subheader("📚 Részletes útmutató minden táblázathoz és fogalomhoz")
    st.caption("Nyisd le azt a részt, amelyikre kíváncsi vagy — az összes mutató, oszlop és szabály közérthetően, példákkal.")
    _render_static_guide_sections()
