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
from chart_ai import analyze_chart_with_gemini, list_available_models, DEFAULT_MODELS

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

# ---- 1. PDF Feltöltés ----
uploaded_pdf = st.file_uploader(
    "📄 Töltsd fel a friss OD Playbook PDF-et",
    type=["pdf"],
    help="Telefonon a Discordból mentett vagy megosztott PDF-et válaszd ki.",
)

if not uploaded_pdf:
    st.info("⬆️ Tölts fel egy **OD sorozat playbook PDF**-et a kezdéshez. Feltöltés után automatikusan kiolvassa a szinteket, az A–D playbookokat, átszámolja ES-re, és rangsorolja a legaktuálisabb ötleteket.")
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
tab1, tab2, tab3, tab4 = st.tabs(
    ["🎯 Playbookok", "📊 Szintek & Létra", "📸 5p Chart AI", "📈 Változások & Stat"]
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
                with st.spinner("5 perces gyertyaszerkezet és playbook-szintek összevetése..."):
                    try:
                        ai_text = analyze_chart_with_gemini(
                            api_key=gemini_key,
                            image_bytes=chart_img.getvalue(),
                            parsed=parsed,
                            ev=ev,
                            chart_instrument=chart_instrument,
                            user_note=user_note,
                            model_name=gemini_model,
                        )
                        st.markdown(ai_text)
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
