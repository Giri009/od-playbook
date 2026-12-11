"""
OD Playbook Kiértékelő Motor (UI-független üzleti logika)
- Magyar idő átváltás (ET + offset)
- SPX -> ES futures átszámítás
- Setup-pontozás (0-100) + indoklás
- 3×5 perces megerősítés / érvénytelenítés szabály ellenőrzése
- Veszélyjelző (drift, rezsim-ellentmondás, előjelváltás, kiolvasási eltérés)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from parser import LevelRow, ParsedPlaybook, PlaybookRow


def et_to_hu(time_str: str, offset_hours: int = 6) -> str:
    if not time_str or ":" not in time_str:
        return time_str
    try:
        hh, mm = [int(x) for x in time_str.strip().split(":")[:2]]
        hh_hu = (hh + offset_hours) % 24
        return f"{hh_hu:02d}:{mm:02d}"
    except ValueError:
        return time_str


@dataclass
class AlertItem:
    severity: str  # HIGH, MEDIUM, INFO
    title: str
    detail: str


@dataclass
class EvaluatedPlaybook:
    playbook: PlaybookRow
    score: int
    tier: str  # ERŐS, KÖZEPES, KISEBB BIZALMÚ
    status: str  # ZÓNÁBAN / AKTÍV, MEGERŐSÍTETT KITÖRÉS, KÖZEL, VÁRAKOZIK, ÉRVÉNYTELENÍTÉS KÖZELÉBEN, ÉRVÉNYTELEN
    status_color: str  # green, blue, amber, gray, red
    distance_pts: Optional[float]
    room_to_target_pts: Optional[float]
    trigger_es_str: str
    targets_es_str: str
    inv_es_str: str
    rule_5m_note: str
    reasons: List[str] = field(default_factory=list)
    hazards: List[str] = field(default_factory=list)


@dataclass
class EvaluationResult:
    section_hu: str
    next_report_hu: str
    drift_live_time_hu: str
    current_spx: Optional[float]
    current_es: Optional[float]
    es_spread: float
    price_drift_from_snapshot: Optional[float]
    active_zone_note: str
    alerts: List[AlertItem]
    playbooks: List[EvaluatedPlaybook]
    levels_enriched: List[Dict[str, Any]]


def _fmt_price(val: Optional[float]) -> str:
    if val is None:
        return "—"
    return f"{val:.1f}" if abs(val - round(val)) > 1e-6 else f"{int(round(val))}"


def _find_anchor_levels(pb: PlaybookRow, levels: List[LevelRow]) -> List[LevelRow]:
    if pb.trigger_low is None or pb.trigger_high is None:
        return []
    anchors = []
    for lv in levels:
        if lv.high >= pb.trigger_low - 0.1 and lv.low <= pb.trigger_high + 0.1:
            anchors.append(lv)
    return anchors


def _check_three_closes(closes: List[float], level: float, side: str, far_level: float) -> Dict[str, Any]:
    """
    Playbook-szabály:
    3 egymást követő 5 perces zárás a szint adott oldalán, és legalább egy 3 pontnál messzebb (far_level).
    """
    if not closes:
        return {"triggered": False, "streak": 0, "has_far": False, "note": "Nincs 5 perces zárás adat megadva."}

    def on_side(c: float) -> bool:
        return c < level if side == "below" else c > level

    def is_far(c: float) -> bool:
        return c <= far_level if side == "below" else c >= far_level

    # Teljes sorozatban megnézzük, volt-e már 3 egymást követő
    triggered = False
    for i in range(len(closes) - 2):
        window = closes[i : i + 3]
        if all(on_side(c) for c in window) and any(is_far(c) for c in window):
            triggered = True
            break

    # Aktuális (legutóbbi) zsinór számolása
    streak = 0
    has_far = False
    for c in reversed(closes):
        if on_side(c):
            streak += 1
            if is_far(c):
                has_far = True
        else:
            break

    dir_hu = "alatt" if side == "below" else "fölött"
    if triggered:
        cmp_sym = "≤" if side == "below" else "≥"
        note = f"TELJESÜLT: 3 egymást követő 5p zárás {_fmt_price(level)} {dir_hu} (egy {cmp_sym} {_fmt_price(far_level)})!"
    elif streak >= 2:
        far_txt = "3p túlfutás megvan" if has_far else f"{_fmt_price(far_level)} még nem volt meg"
        note = f"FIGYELEM: {streak}/3 egymást követő 5p zárás {_fmt_price(level)} {dir_hu} ({far_txt})."
    elif streak == 1:
        note = f"1/3 5p zárás {_fmt_price(level)} {dir_hu}."
    else:
        note = f"Tiszta: legutóbbi 5p zárás ({closes[-1]:.1f}) a jó oldalon."

    return {"triggered": triggered, "streak": streak, "has_far": has_far, "note": note}


def _score_playbook(pb: PlaybookRow, parsed: ParsedPlaybook) -> tuple[int, str, List[str], List[str]]:
    score = 55
    reasons: List[str] = []
    hazards: List[str] = []

    anchors = _find_anchor_levels(pb, parsed.levels)
    hold_anchors = [a for a in anchors if a.role in ("support", "resistance", "ceiling", "weak_spot")]
    if not hold_anchors:
        hold_anchors = anchors

    if hold_anchors:
        # Legjobb horgonyszint mai GEX-e
        best_today = max((a.today_gex_live if a.today_gex_live is not None else (a.today_gex or 0.0)) for a in hold_anchors)
        best_map = max((a.map_gex or 0.0) for a in hold_anchors)

        if any(a.strongest_hold for a in hold_anchors) or best_today >= 10.0:
            score += 24
            reasons.append(f"Kiemelkedő mai GEX fal (+{best_today:.2f} M/pt – a nap legerősebb holdja)")
        elif best_today >= 4.0:
            score += 16
            reasons.append(f"Erős mai GEX szint (+{best_today:.2f} M/pt)")
        elif best_today >= 2.0:
            score += 10
            reasons.append(f"Stabil mai GEX támasz/ellenállás (+{best_today:.2f} M/pt)")
        elif best_today > 0:
            score += 3
            reasons.append(f"Mérsékelt mai GEX (+{best_today:.2f} M/pt)")

        if best_map >= 5.0:
            score += 12
            reasons.append(f"Térkép GEX erősen megerősíti (+{best_map:.2f})")
        elif best_map >= 1.5:
            score += 7
            reasons.append(f"Térkép GEX is pozitív (+{best_map:.2f})")
        elif best_map < 0:
            score -= 8
            hazards.append(f"Térkép GEX negatív ({best_map:.2f}) – magasabb áttörési kockázat")

        if all(a.low_confidence for a in hold_anchors):
            score -= 12
            hazards.append("A riport 'kisebb bizalommal' jelöli a fő szintet")
        elif any(a.low_confidence for a in hold_anchors):
            score -= 5
            hazards.append("A sáv egyik széle 'kisebb bizalommal' szerepel")

        # Ügyfél opcióeladás (pozitív gamma forrás)
        total_sold = sum(a.sold_calls + a.sold_puts for a in hold_anchors)
        if total_sold >= 2000:
            score += 10
            reasons.append(f"Nagyon erős ügyfél opcióeladás ({total_sold:,} db)".replace(",", " "))
        elif total_sold >= 500:
            score += 6
            reasons.append(f"Ügyfél opcióeladás támogatja a szintet ({total_sold:,} db)".replace(",", " "))

        # Élő második kiolvasás iránya
        for a in hold_anchors:
            if a.today_gex is not None and a.today_gex_live is not None:
                if a.today_gex_live > a.today_gex * 1.05:
                    score += 5
                    reasons.append(f"Élő frissítésen ({a.today_gex_live_time}) tovább erősödött ({a.today_gex:+.2f} → {a.today_gex_live:+.2f})")
                elif a.today_gex_live < a.today_gex * 0.8:
                    score -= 8
                    hazards.append(f"Élő frissítésen ({a.today_gex_live_time}) gyengült ({a.today_gex:+.2f} → {a.today_gex_live:+.2f})")

        # Cap a szint fölött (LONG-nál gyorsíthat felfelé!)
        if pb.direction == "LONG" and any(a.has_cap_above for a in hold_anchors):
            caps = [int(a.has_cap_above) for a in hold_anchors if a.has_cap_above]
            reasons.append(f"Cap fölötte ({caps[0]}): pattanásnál gyorsíthatja az első elindulást")

    # Kitörés / tartás típusú setup nehezebb, amíg nem erősítette meg 3 gyertya
    if pb.trigger_type in ("hold_above", "hold_below"):
        score -= 6
        hazards.append("Kitörés/tartás setup: szigorú 3×5 perces megerősítés szükséges belépés előtt")

    # Gyorsító zóna vagy gyenge célárak útközben
    if "gyorsító" in pb.next_level_text.lower():
        hazards.append("Útközben gyorsító strike/zóna – hirtelen kilengésre számíts")
    if "kisebb bizalommal" in pb.next_level_text.lower():
        hazards.append("A célár(ak) egy része kisebb bizalmú szint")

    # Vol / Flow módosítók
    mod_l = pb.modifiers.lower()
    if "nem számít" not in mod_l and mod_l:
        reasons.append(f"Aktív Vol/Flow módosító: {pb.modifiers}")

    # Térkép amplifying kockázat
    if "amplifying" in parsed.map_regime.lower() and pb.trigger_type in ("bounce_support", "reject_resistance"):
        hazards.append(f"Térkép amplifying ({parsed.map_net_gex:+.2f}): túlfutásokra figyelj, ne kapkodd el a fordulót")

    score = max(10, min(98, score))
    if score >= 75:
        tier = "ERŐS"
    elif score >= 58:
        tier = "KÖZEPES"
    else:
        tier = "KISEBB BIZALMÚ"

    return score, tier, reasons, hazards


def evaluate_playbook(
    parsed: ParsedPlaybook,
    current_spx: Optional[float] = None,
    es_spread: float = 0.0,
    closes_5m: Optional[List[float]] = None,
    hu_offset: int = 6,
) -> EvaluationResult:
    eff_spx = current_spx if current_spx is not None else parsed.snapshot_price
    eff_es = (eff_spx + es_spread) if eff_spx is not None else None
    closes_5m = closes_5m or []

    drift = None
    if eff_spx is not None and parsed.snapshot_price is not None:
        drift = round(eff_spx - parsed.snapshot_price, 2)

    # Melyik zónában áll épp az ár?
    active_zone_note = "Semleges sávban"
    if eff_spx is not None:
        for lv in parsed.levels:
            if lv.low - 2.0 <= eff_spx <= lv.high + 2.0:
                active_zone_note = f"{lv.strike_label} ({lv.role}) közelében/benne"
                break

    # Veszélyjelzők összegyűjtése
    alerts: List[AlertItem] = []

    if parsed.drift_warning:
        alerts.append(
            AlertItem(
                severity="HIGH",
                title="Riport-írás közbeni árfolyam-eltolódás",
                detail=parsed.drift_warning,
            )
        )

    if drift is not None and abs(drift) >= 8.0:
        alerts.append(
            AlertItem(
                severity="HIGH",
                title=f"Nagy eltérés a pillanatképhez képest ({drift:+.1f} pont)",
                detail=(
                    f"A {parsed.section_et} ET pillanatkép ára {_fmt_price(parsed.snapshot_price)} volt, "
                    f"a mostani SPX ár {eff_spx:.1f}. A GEX-könyv 60–90 perc alatt átíródhat!"
                ),
            )
        )

    if (
        "steadying" in parsed.today_regime.lower()
        and "amplifying" in parsed.map_regime.lower()
    ) or (
        "amplifying" in parsed.today_regime.lower()
        and "steadying" in parsed.map_regime.lower()
    ):
        alerts.append(
            AlertItem(
                severity="MEDIUM",
                title="Rezsim-ellentmondás (Mai vs. Térkép)",
                detail=(
                    f"Mai nettó GEX: {parsed.today_net_gex:+.2f} ({parsed.today_regime}), "
                    f"de a teljes térkép: {parsed.map_net_gex:+.2f} ({parsed.map_regime})."
                ),
            )
        )

    # 20%+ két kiolvasás eltérés
    diff_strikes = [lv for lv in parsed.levels if lv.reading_diff]
    if diff_strikes:
        txt = ", ".join(f"{lv.strike_label} ({lv.today_gex_raw})" for lv in diff_strikes)
        alerts.append(
            AlertItem(
                severity="MEDIUM",
                title="Gyorsan változó strike-ok (>20% élő eltérés)",
                detail=f"A két kiolvasás jelentősen eltért: {txt}.",
            )
        )

    # Előjelet váltott strike-ok a jelenlegi ár ±35 pontján belül
    if eff_spx is not None:
        near_flips = [
            lv
            for lv in parsed.levels
            if lv.sign_flipped and abs(((lv.low + lv.high) / 2.0) - eff_spx) <= 35.0
        ]
        if near_flips:
            txt = ", ".join(f"{lv.strike_label} ({lv.change_text})" for lv in near_flips)
            alerts.append(
                AlertItem(
                    severity="INFO",
                    title="Friss előjelváltások az ár ±35 pontján belül",
                    detail=txt,
                )
            )

        # Ha az ár épp gyorsító zónában van
        in_acc = [
            lv
            for lv in parsed.levels
            if lv.role == "accelerator" and (lv.low - 2.5 <= eff_spx <= lv.high + 2.5)
        ]
        if in_acc:
            names = ", ".join(f"{lv.strike_label} (GEX {lv.today_gex:+.2f})" for lv in in_acc if lv.today_gex is not None)
            alerts.append(
                AlertItem(
                    severity="HIGH",
                    title="Az ár gyorsító zónában / strike-on áll!",
                    detail=f"Aktuális SPX ({eff_spx:.1f}) közvetlen közelében: {names}. Hirtelen impulzusmozgás várható.",
                )
            )

    # Playbookok kiértékelése
    eval_pbs: List[EvaluatedPlaybook] = []
    for pb in parsed.playbooks:
        score, tier, reasons, hazards = _score_playbook(pb, parsed)

        # Távolság a trigger zónától
        dist_pts: Optional[float] = None
        if eff_spx is not None and pb.trigger_low is not None and pb.trigger_high is not None:
            if pb.trigger_low <= eff_spx <= pb.trigger_high:
                dist_pts = 0.0
            elif eff_spx > pb.trigger_high:
                dist_pts = round(pb.trigger_high - eff_spx, 1)  # negatív = lefelé kell menni
            else:
                dist_pts = round(pb.trigger_low - eff_spx, 1)   # pozitív = felfelé kell menni

        # Potenciális mozgástér az első fő célárig
        room_pts: Optional[float] = None
        if pb.targets and pb.trigger_low is not None and pb.trigger_high is not None:
            anchor_mid = (pb.trigger_low + pb.trigger_high) / 2.0
            room_pts = round(abs(pb.targets[0] - anchor_mid), 1)

        # 5 perces szabály ellenőrzése
        inv_check = (
            _check_three_closes(closes_5m, pb.inv_level, pb.inv_side, pb.inv_far_level)
            if (pb.inv_level is not None and pb.inv_side and pb.inv_far_level is not None)
            else {"triggered": False, "streak": 0, "note": "Nincs számszerű érvénytelenítési szint."}
        )

        # Élő státusz meghatározása
        status = "VÁRAKOZIK"
        status_color = "gray"
        rule_note = inv_check["note"]

        if pb.trigger_type == "hold_above" and pb.trigger_high is not None:
            act_check = _check_three_closes(closes_5m, pb.trigger_high, "above", pb.trigger_high + 3.0)
            if act_check["triggered"]:
                if inv_check["triggered"] and closes_5m and closes_5m[-1] < pb.trigger_high:
                    status = "ÉRVÉNYTELEN (3×5p)"
                    status_color = "red"
                    rule_note = f"Kitörés után visszaesett: {inv_check['note']}"
                else:
                    status = "MEGERŐSÍTETT KITÖRÉS"
                    status_color = "green"
                    rule_note = f"AKTIVÁLÓDOTT: {act_check['note']}"
            elif eff_spx is not None and eff_spx > pb.trigger_high:
                status = "KITÖRÉS TESZT (ZÓNÁBAN)"
                status_color = "blue"
                rule_note = f"Aktiválódás: {act_check['note']}"
            else:
                rule_note = f"Még nem aktiválódott (3×5p zárás kell {_fmt_price(pb.trigger_high)} fölött, egy ≥ {_fmt_price(pb.trigger_high + 3.0)})."
                if dist_pts is not None and abs(dist_pts) <= 12.0:
                    status = "KÖZEL"
                    status_color = "amber"
        elif pb.trigger_type == "hold_below" and pb.trigger_low is not None:
            act_check = _check_three_closes(closes_5m, pb.trigger_low, "below", pb.trigger_low - 3.0)
            if act_check["triggered"]:
                if inv_check["triggered"] and closes_5m and closes_5m[-1] > pb.trigger_low:
                    status = "ÉRVÉNYTELEN (3×5p)"
                    status_color = "red"
                    rule_note = f"Letörés után visszahúzott: {inv_check['note']}"
                else:
                    status = "MEGERŐSÍTETT LETÖRÉS"
                    status_color = "green"
                    rule_note = f"AKTIVÁLÓDOTT: {act_check['note']}"
            elif eff_spx is not None and eff_spx < pb.trigger_low:
                status = "LETÖRÉS TESZT (ZÓNÁBAN)"
                status_color = "blue"
                rule_note = f"Aktiválódás: {act_check['note']}"
            else:
                rule_note = f"Még nem aktiválódott (3×5p zárás kell {_fmt_price(pb.trigger_low)} alatt, egy ≤ {_fmt_price(pb.trigger_low - 3.0)})."
                if dist_pts is not None and abs(dist_pts) <= 12.0:
                    status = "KÖZEL"
                    status_color = "amber"
        elif inv_check["triggered"]:
            status = "ÉRVÉNYTELEN (3×5p)"
            status_color = "red"
        else:
            # Bounce / Reject típusú zóna-setup
            if inv_check["streak"] >= 2:
                status = "VESZÉLY (2/3 ROSSZ ZÁRÁS)"
                status_color = "red"
            elif eff_spx is not None and pb.inv_level is not None and (
                (pb.inv_side == "below" and eff_spx < pb.inv_level - 3.0)
                or (pb.inv_side == "above" and eff_spx > pb.inv_level + 3.0)
            ):
                status = "ZÓNÁN TÚL (FIGYELD A 3×5p ZÁRÁST)"
                status_color = "red"
            elif dist_pts is not None and abs(dist_pts) <= 6.0:
                status = "ZÓNÁBAN / AKTÍV"
                status_color = "green"
            elif dist_pts is not None and abs(dist_pts) <= 15.0:
                status = "KÖZEL"
                status_color = "amber"

        # ES átszámított stringek
        if pb.trigger_low is not None and pb.trigger_high is not None:
            if pb.trigger_low == pb.trigger_high:
                trigger_es_str = _fmt_price(pb.trigger_low + es_spread)
            else:
                trigger_es_str = f"{_fmt_price(pb.trigger_low + es_spread)}–{_fmt_price(pb.trigger_high + es_spread)}"
        else:
            trigger_es_str = "—"

        targets_es_str = (
            ", ".join(_fmt_price(t + es_spread) for t in pb.targets) if pb.targets else "—"
        )
        if pb.inv_level is not None and pb.inv_side:
            side_hu = "alatt" if pb.inv_side == "below" else "fölött"
            inv_es_str = f"3×5p {_fmt_price(pb.inv_level + es_spread)} {side_hu} (egy {_fmt_price((pb.inv_far_level or pb.inv_level) + es_spread)})"
        else:
            inv_es_str = "—"

        eval_pbs.append(
            EvaluatedPlaybook(
                playbook=pb,
                score=score,
                tier=tier,
                status=status,
                status_color=status_color,
                distance_pts=dist_pts,
                room_to_target_pts=room_pts,
                trigger_es_str=trigger_es_str,
                targets_es_str=targets_es_str,
                inv_es_str=inv_es_str,
                rule_5m_note=rule_note,
                reasons=reasons,
                hazards=hazards,
            )
        )

    # Rangsorolás: előbb az aktív/közeli élő setupok, azon belül pontszám szerint
    status_priority = {
        "ZÓNÁBAN / AKTÍV": 0,
        "MEGERŐSÍTETT KITÖRÉS": 0,
        "MEGERŐSÍTETT LETÖRÉS": 0,
        "KITÖRÉS TESZT (ZÓNÁBAN)": 1,
        "LETÖRÉS TESZT (ZÓNÁBAN)": 1,
        "KÖZEL": 2,
        "VÁRAKOZIK": 3,
        "VESZÉLY (2/3 ROSSZ ZÁRÁS)": 4,
        "ZÓNÁN TÚL (FIGYELD A 3×5p ZÁRÁST)": 4,
        "ÉRVÉNYTELEN (3×5p)": 5,
    }
    eval_pbs.sort(key=lambda e: (status_priority.get(e.status, 3), -e.score))

    # Szint-tábla kiegészítése élő távolsággal és ES árakkal
    role_hu = {
        "ceiling": "Ceiling",
        "weak_spot": "Weak Spot",
        "resistance": "Ellenállás",
        "support": "Támasz",
        "accelerator": "Gyorsító",
        "other": "Egyéb",
    }
    levels_enriched: List[Dict[str, Any]] = []
    for lv in parsed.levels:
        mid = (lv.low + lv.high) / 2.0
        live_dist = round(mid - eff_spx, 1) if eff_spx is not None else None
        es_str = (
            _fmt_price(lv.low + es_spread)
            if lv.low == lv.high
            else f"{_fmt_price(lv.low + es_spread)}–{_fmt_price(lv.high + es_spread)}"
        )
        flags = []
        if lv.strongest_hold:
            flags.append("⭐ Legerősebb hold")
        if lv.low_confidence:
            flags.append("⚠️ Kisebb bizalom")
        if lv.has_cap_above:
            flags.append(f"🚀 Cap fölötte ({int(lv.has_cap_above)})")
        if lv.sign_flipped:
            flags.append("🔄 Előjelváltás")
        if lv.reading_diff:
            flags.append("⚡ >20% eltérés")

        levels_enriched.append(
            {
                "SPX": lv.strike_label,
                "ES": es_str,
                "Szerep": role_hu.get(lv.role, lv.role),
                "role_raw": lv.role,
                "mid_spx": mid,
                "Táv (élő pt)": live_dist,
                "Mai GEX": lv.today_gex_live if lv.today_gex_live is not None else lv.today_gex,
                "Mai GEX (nyers)": lv.today_gex_raw,
                "Térkép GEX": lv.map_gex,
                "Jelzések": " · ".join(flags) if flags else "—",
                "Ügyfelek": lv.customers,
                "Változás": lv.change_text,
            }
        )

    return EvaluationResult(
        section_hu=et_to_hu(parsed.section_et, hu_offset),
        next_report_hu=et_to_hu(parsed.next_report_et, hu_offset),
        drift_live_time_hu=et_to_hu(parsed.drift_live_time_et, hu_offset),
        current_spx=eff_spx,
        current_es=eff_es,
        es_spread=es_spread,
        price_drift_from_snapshot=drift,
        active_zone_note=active_zone_note,
        alerts=alerts,
        playbooks=eval_pbs,
        levels_enriched=levels_enriched,
    )
