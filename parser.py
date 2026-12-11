"""
OD Sorozat Playbook PDF Parser (v2 – rugalmas, több szekciót és eltérő oszlopokat is kezel)
Kizárólag pypdf layout-módot használ, így könnyű, gyors és később bármilyen
mobil backendbe (FastAPI) vagy botba változtatás nélkül átemelhető.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field, asdict
from typing import Any, BinaryIO, Dict, List, Optional, Tuple
import pypdf


def _norm_spaces(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _parse_hu_float(raw: str) -> Optional[float]:
    if not raw:
        return None
    s = raw.strip().replace("\u2212", "-").replace("–", "-").replace("—", "-").replace(" ", "")
    m = re.search(r"([+-]?\d+(?:[,.]\d+)?)", s)
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", "."))
    except ValueError:
        return None


def _join_wrapped_lines(lines: List[str]) -> str:
    """Intelligensen összefűzi a cellán belül megtört szavakat/számokat."""
    cleaned = [ln.strip() for ln in lines if ln.strip()]
    if not cleaned:
        return ""
    out = cleaned[0]
    for nxt in cleaned[1:]:
        if re.search(r"[\d,–−-]$", out) and re.match(r"^\d", nxt):
            out += nxt
        elif (
            re.search(r"(lehetsé|FOLYAMATBA|AKTIVÁL|ÉRVÉNYTELEN)$", out)
            and re.match(r"^(ges|N|ÓDOTT)", nxt)
        ):
            out += nxt
        elif re.search(r"-$", out) and not out.endswith(" -"):
            out += nxt
        else:
            out += " " + nxt
    return _norm_spaces(out)


def _find_dynamic_columns(
    header_line: str,
    col_specs: List[Tuple[str, str]],
    required_keys: List[str],
) -> Optional[List[Tuple[str, int]]]:
    """
    Rugalmas oszlopfejléc-kereső regex alapon.
    Kezeli, ha néhány opcionális oszlop (pl. 'Változás' az 1. szekcióban) hiányzik,
    vagy ha a pypdf több szóközt tesz a fejléc szavai közé.
    """
    found: List[Tuple[str, int]] = []
    search_from = 0
    for key, pattern in col_specs:
        m = re.search(pattern, header_line[search_from:], re.I)
        if m:
            abs_pos = search_from + m.start()
            found.append((key, abs_pos))
            search_from = abs_pos + max(1, len(m.group(0)))

    found_keys = {k for k, _ in found}
    if not all(rk in found_keys for rk in required_keys):
        return None
    found.sort(key=lambda item: item[1])
    return found


def _slice_named_columns(line: str, cols: List[Tuple[str, int]]) -> Dict[str, str]:
    cells: Dict[str, str] = {}
    for i, (key, start) in enumerate(cols):
        end = cols[i + 1][1] if i + 1 < len(cols) else len(line)
        s = max(0, start - 2) if i > 0 else 0
        e = max(s, end - 2) if i + 1 < len(cols) else len(line)
        cells[key] = line[s:e].strip()
    return cells


def _is_footer(line: str) -> bool:
    s = line.strip()
    if not s:
        return False
    if s.startswith("A riport az opciós könyv adott időpontbeli állapotát"):
        return True
    if re.fullmatch(r"\d{1,2}", s):
        return True
    return False


def _is_major_section_header(line: str) -> bool:
    s = line.strip()
    return bool(
        re.match(r"^\d+\.\s*szekció\s*[·•|–-]", s, re.I)
        or re.match(r"^(?:Módszer és hiányok|Függelék|Strike-tábla|Napi összefoglaló)\b", s, re.I)
    )


def _is_subsection_header(line: str) -> bool:
    s = line.strip()
    return bool(
        re.match(
            r"^\d+\.\s+(?:A szekció|Visszanézés|Mi változott|Piaci kép|Szintek|Playbookok|Összefoglal|Zárás)",
            s,
            re.I,
        )
    )


@dataclass
class LevelRow:
    strike_label: str
    low: float
    high: float
    label_text: str
    dist_text: str
    today_gex: Optional[float]
    today_gex_live: Optional[float]
    today_gex_live_time: Optional[str]
    today_gex_raw: str
    map_gex: Optional[float]
    map_gex_raw: str
    customers: str
    change_text: str
    role: str = "other"
    low_confidence: bool = False
    is_cap: bool = False
    has_cap_above: Optional[float] = None
    sign_flipped: bool = False
    reading_diff: bool = False
    strongest_hold: bool = False
    sold_calls: int = 0
    sold_puts: int = 0
    bought_calls: int = 0
    bought_puts: int = 0


@dataclass
class PlaybookRow:
    code: str
    name: str
    condition_ha: str
    confirmation: str
    trade_raw: str
    direction: str
    next_level_text: str
    invalidation_text: str
    modifiers: str
    trigger_low: Optional[float] = None
    trigger_high: Optional[float] = None
    trigger_type: str = "zone"
    targets: List[float] = field(default_factory=list)
    inv_level: Optional[float] = None
    inv_far_level: Optional[float] = None
    inv_side: Optional[str] = None


@dataclass
class ReviewRow:
    pb: str
    mit_mondott: str
    cimke: str
    mi_tortent: str
    vol_flow: str


@dataclass
class ParsedPlaybook:
    date: str = ""
    symbol: str = "SPX"
    mode: str = "élő"
    section_num: Optional[int] = None
    section_et: str = ""
    section_title: str = ""
    next_report_et: str = ""
    snapshot_price: Optional[float] = None
    weak_spot: Optional[float] = None
    ceiling: Optional[float] = None
    today_net_gex: Optional[float] = None
    today_regime: str = ""
    map_net_gex: Optional[float] = None
    map_regime: str = ""
    next_3_exp_gex: Optional[float] = None
    daily_1sigma: Optional[float] = None
    drift_warning: str = ""
    drift_live_price: Optional[float] = None
    drift_live_time_et: str = ""
    changes: List[str] = field(default_factory=list)
    market_picture: Dict[str, str] = field(default_factory=dict)
    levels: List[LevelRow] = field(default_factory=list)
    playbooks: List[PlaybookRow] = field(default_factory=list)
    reviews: List[ReviewRow] = field(default_factory=list)
    thresholds_note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _extract_customer_counts(text: str) -> Tuple[int, int, int, int]:
    """Visszaadja: (sold_calls, sold_puts, bought_calls, bought_puts)."""
    sold_c = sold_p = bought_c = bought_p = 0
    s = text.lower()
    m_both = re.search(
        r"([\d ]+)\s*call(?:t)?\s*és\s*([\d ]+)\s*put(?:ot)?\s*(eladtak|eladva|vettek|vett)",
        s,
    )
    if m_both:
        c = int(m_both.group(1).replace(" ", ""))
        p = int(m_both.group(2).replace(" ", ""))
        if "elad" in m_both.group(3):
            sold_c += c
            sold_p += p
        else:
            bought_c += c
            bought_p += p
        return sold_c, sold_p, bought_c, bought_p

    for part in re.split(r"[,;]", s):
        m_c = re.search(r"([\d ]+)\s*call(?:t)?\s*(eladtak|eladva|vettek|vett)", part)
        if m_c:
            val = int(m_c.group(1).replace(" ", ""))
            if "elad" in m_c.group(2):
                sold_c += val
            else:
                bought_c += val
        m_p = re.search(r"([\d ]+)\s*put(?:ot)?\s*(eladtak|eladva|vettek|vett)", part)
        if m_p:
            val = int(m_p.group(1).replace(" ", ""))
            if "elad" in m_p.group(2):
                sold_p += val
            else:
                bought_p += val
    return sold_c, sold_p, bought_c, bought_p


def _classify_level(row: LevelRow) -> None:
    lbl = row.label_text.lower()
    chg = row.change_text.lower()

    row.low_confidence = "kisebb bizalommal" in lbl
    row.is_cap = "cap " in lbl and "fölötte cap" not in lbl
    row.sign_flipped = "előjelet váltott" in chg
    row.reading_diff = "két kiolvasás eltér" in chg
    row.strongest_hold = "legerősebb hold" in lbl

    m_cap = re.search(r"fölötte cap\s*(\d{4,5})", lbl)
    if m_cap:
        row.has_cap_above = float(m_cap.group(1))

    if "ceiling" in lbl:
        row.role = "ceiling"
    elif "weak spot" in lbl:
        row.role = "weak_spot"
    elif "gyorsító" in lbl:
        row.role = "accelerator"
    elif "támasz" in lbl:
        row.role = "support"
    elif "ellenállás" in lbl:
        row.role = "resistance"
    else:
        row.role = "other"

    sc, sp, bc, bp = _extract_customer_counts(row.customers)
    row.sold_calls, row.sold_puts, row.bought_calls, row.bought_puts = sc, sp, bc, bp


def _enrich_playbook(pb: PlaybookRow) -> None:
    tr = pb.trade_raw.lower()
    if "long" in tr:
        pb.direction = "LONG"
    elif "short" in tr:
        pb.direction = "SHORT"
    else:
        pb.direction = "NEUTRAL"

    name_l = pb.name.lower()
    ha_l = pb.condition_ha.lower()

    if "visszapattanás" in name_l or "támaszról" in name_l:
        pb.trigger_type = "bounce_support"
    elif "visszafordulás" in name_l or "ellenállásról" in name_l:
        pb.trigger_type = "reject_resistance"
    elif "fölfelé" in name_l or "fölött" in name_l or "fölé" in ha_l or "fölött" in ha_l:
        pb.trigger_type = "hold_above"
    elif "lefelé" in name_l or "alatt" in name_l or "alatt" in ha_l:
        pb.trigger_type = "hold_below"

    rng = re.search(r"(\d{4,5})\s*[–−-]\s*(\d{4,5})", pb.name) or re.search(
        r"(\d{4,5})\s*[–−-]\s*(\d{4,5})", pb.condition_ha
    )
    if rng:
        a, b = float(rng.group(1)), float(rng.group(2))
        pb.trigger_low, pb.trigger_high = min(a, b), max(a, b)
    else:
        m_lvl = re.search(r"(\d{4,5})", pb.name) or re.search(r"(\d{4,5})", pb.condition_ha)
        if m_lvl:
            v = float(m_lvl.group(1))
            pb.trigger_low = pb.trigger_high = v

    clean_tgt = re.sub(r"\([^)]*\)", "", pb.next_level_text)
    clean_tgt = re.split(r"útközben", clean_tgt, flags=re.I)[0]
    raw_strikes = [float(x) for x in re.findall(r"\b(\d{4,5})\b", clean_tgt)]
    seen = set()
    pb.targets = []
    for s in raw_strikes:
        if s not in seen:
            seen.add(s)
            pb.targets.append(s)

    inv_l = pb.invalidation_text.lower()
    m_inv = re.search(r"(\d{4,5})\s*(alatt|fölött|felett)", inv_l)
    if m_inv:
        pb.inv_level = float(m_inv.group(1))
        pb.inv_side = "below" if "alatt" in m_inv.group(2) else "above"
    m_far = re.search(r"egy\s*(\d{4,5})\s*(alatt|fölött|felett)", inv_l)
    if m_far:
        pb.inv_far_level = float(m_far.group(1))
    elif pb.inv_level is not None and pb.inv_side is not None:
        pb.inv_far_level = pb.inv_level - 3.0 if pb.inv_side == "below" else pb.inv_level + 3.0


def _slice_latest_section_lines(lines: List[str]) -> List[str]:
    """
    Ha egy PDF több teljes szekciót is tartalmaz, a legutolsó (legfrissebb)
    szekciótól kezdődő sorokat adja vissza.
    """
    sec_indices = [
        i
        for i, ln in enumerate(lines)
        if re.match(r"^\d+\.\s*szekció\s*[·•|–-]\s*\d{2}:\d{2}\s*ET", ln.strip(), re.I)
    ]
    if not sec_indices:
        return lines
    return lines[sec_indices[-1] :]


def parse_playbook_pdf(file_obj: BinaryIO | str | bytes) -> ParsedPlaybook:
    if isinstance(file_obj, bytes):
        reader = pypdf.PdfReader(io.BytesIO(file_obj))
    else:
        reader = pypdf.PdfReader(file_obj)

    pages_plain = [p.extract_text() or "" for p in reader.pages]
    pages_layout = [p.extract_text(extraction_mode="layout") or "" for p in reader.pages]
    full_plain = "\n".join(pages_plain)

    res = ParsedPlaybook()

    # 1. Alap fejléc adatok (1. oldal / teljes dokumentum)
    m_date = re.search(r"OD sorozat\s*(\d{4}-\d{2}-\d{2})", full_plain, re.I)
    if m_date:
        res.date = m_date.group(1)

    m_sym = re.search(r"Szimbólum:\s*([A-Z0-9]+)", full_plain)
    if m_sym:
        res.symbol = m_sym.group(1)

    m_mode = re.search(r"Mód:\s*([^\s·•]+)", full_plain)
    if m_mode:
        res.mode = m_mode.group(1)

    # 2. A legutolsó (legfrissebb) teljes szekció kiválasztása
    sec_matches = list(
        re.finditer(
            r"(\d+)\.\s*szekció\s*[·•|–-]\s*(\d{2}:\d{2})\s*ET\s*[·•|–-]?\s*([^\n]*)",
            full_plain,
            re.I,
        )
    )
    if sec_matches:
        last_sec = sec_matches[-1]
        res.section_num = int(last_sec.group(1))
        res.section_et = last_sec.group(2)
        res.section_title = last_sec.group(3).strip()
        active_plain = full_plain[last_sec.start() :]
    else:
        active_plain = full_plain

    m_price = re.search(r"Ár\s+([\d,]+)", active_plain)
    if m_price:
        res.snapshot_price = _parse_hu_float(m_price.group(1))

    m_range = re.search(
        r"tartomány\s+(\d{4,5})\s*\(weak spot\)\s*[–−-]\s*(\d{4,5})\s*\(ceiling\)",
        active_plain,
        re.I,
    )
    if m_range:
        res.weak_spot = float(m_range.group(1))
        res.ceiling = float(m_range.group(2))

    m_today_gex = re.search(
        r"mai nettó\s*([+-−–]?\d+(?:,\d+)?)\s*\(([^)]+)\)", active_plain, re.I
    )
    if m_today_gex:
        res.today_net_gex = _parse_hu_float(m_today_gex.group(1))
        res.today_regime = m_today_gex.group(2).strip()

    m_map_gex = re.search(
        r"térkép nettó\s*([+-−–]?\d+(?:,\d+)?)\s*\(([^)]+)\)", active_plain, re.I
    )
    if m_map_gex:
        res.map_net_gex = _parse_hu_float(m_map_gex.group(1))
        res.map_regime = m_map_gex.group(2).strip()

    m_next3 = re.search(
        r"következő három lejárat\s*([+-−–]?\d+(?:,\d+)?)", active_plain, re.I
    )
    if m_next3:
        res.next_3_exp_gex = _parse_hu_float(m_next3.group(1))

    m_sig = re.search(r"napi 1σ\s*([\d,]+)\s*pont", active_plain, re.I)
    if m_sig:
        res.daily_1sigma = _parse_hu_float(m_sig.group(1))

    m_next_rep = re.search(
        r"Playbookok\s+a\s+következő\s+riportig\s*\((\d{2}:\d{2})\)", active_plain, re.I
    )
    if m_next_rep:
        res.next_report_et = m_next_rep.group(1)

    m_figy = re.search(
        r"(Figyelem:[^\n]+(?:\n[^\n]+)?)(?=\n1\.|\n\d\.)", active_plain
    )
    if m_figy:
        res.drift_warning = _norm_spaces(m_figy.group(1))
        m_lp = re.search(r"(\d{2}:\d{2})-kor\s+([\d,]+)", res.drift_warning)
        if m_lp:
            res.drift_live_time_et = m_lp.group(1)
            res.drift_live_price = _parse_hu_float(m_lp.group(2))

    # Mi változott bullet-ek (bármilyen fejezetszámmal)
    m_chg_blk = re.search(
        r"(?:\d+\.\s*)?Mi változott[^\n]*\n(.*?)(?=\n(?:\d+\.\s*)?Piaci kép|\n(?:\d+\.\s*)?Szintek)",
        active_plain,
        re.S | re.I,
    )
    if m_chg_blk:
        cleaned_lines = [ln for ln in m_chg_blk.group(1).splitlines() if not _is_footer(ln)]
        for item in re.split(r"\n?•\s*", "\n".join(cleaned_lines)):
            txt = _norm_spaces(item)
            if txt:
                res.changes.append(txt)

    # Layout-alapú táblázat-feldolgozás a legfrissebb szekcióból
    all_layout_lines: List[str] = []
    for pg in pages_layout:
        for ln in pg.splitlines():
            if not _is_footer(ln):
                all_layout_lines.append(ln)

    latest_layout_lines = _slice_latest_section_lines(all_layout_lines)

    res.reviews = _parse_reviews_table(latest_layout_lines)
    res.market_picture = _parse_market_picture_table(latest_layout_lines)
    res.levels, res.thresholds_note = _parse_levels_table(latest_layout_lines)
    res.playbooks = _parse_playbooks_table(latest_layout_lines)

    return res


def _parse_reviews_table(lines: List[str]) -> List[ReviewRow]:
    rows: List[ReviewRow] = []
    in_sec = False
    cols: Optional[List[Tuple[str, int]]] = None
    cur: Optional[Dict[str, List[str]]] = None

    col_specs = [
        ("pb", r"\bPB\b"),
        ("mit", r"Mit\s+mondott"),
        ("cimke", r"Címke"),
        ("mi", r"Mi\s+történt"),
        ("vf", r"Vol\s*/\s*flow"),
    ]

    def flush():
        nonlocal cur
        if cur:
            pb = _join_wrapped_lines(cur.get("pb", []))
            if re.fullmatch(r"[A-Z]", pb):
                rows.append(
                    ReviewRow(
                        pb=pb,
                        mit_mondott=_join_wrapped_lines(cur.get("mit", [])),
                        cimke=_join_wrapped_lines(cur.get("cimke", [])),
                        mi_tortent=_join_wrapped_lines(cur.get("mi", [])),
                        vol_flow=_join_wrapped_lines(cur.get("vf", [])),
                    )
                )
        cur = None

    for ln in lines:
        s = ln.strip()
        if re.match(r"^(?:\d+\.\s*)?Visszanézés\b", s, re.I):
            in_sec = True
            continue
        if in_sec and (s.startswith("Szint (") or _is_subsection_header(s) or _is_major_section_header(s)):
            flush()
            break
        if not in_sec:
            continue
        if cols is None:
            found = _find_dynamic_columns(ln, col_specs, required_keys=["pb", "cimke"])
            if found:
                cols = found
            continue
        if not s:
            continue
        cells = _slice_named_columns(ln, cols)
        if re.fullmatch(r"[A-Z]", cells.get("pb", "")):
            flush()
            cur = {k: [v] if v else [] for k, v in cells.items()}
        elif cur is not None:
            for k, v in cells.items():
                if v:
                    cur.setdefault(k, []).append(v)
    flush()
    return rows


def _parse_market_picture_table(lines: List[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    in_sec = False
    cols: Optional[List[Tuple[str, int]]] = None
    cur_key: List[str] = []
    cur_val: List[str] = []
    known_keys = {"Állapot", "Hol áll az ár", "Hogyan", "Bias", "Vol", "Charm", "Flow"}

    col_specs = [
        ("sor", r"\bSor\b"),
        ("olvasat", r"\bOlvasat\b"),
    ]

    def flush():
        nonlocal cur_key, cur_val
        if cur_key:
            k = _join_wrapped_lines(cur_key)
            v = _join_wrapped_lines(cur_val)
            if k:
                out[k] = v
        cur_key, cur_val = [], []

    for ln in lines:
        s = ln.strip()
        if re.match(r"^(?:\d+\.\s*)?Piaci kép\b", s, re.I):
            in_sec = True
            continue
        if in_sec and (_is_subsection_header(s) or _is_major_section_header(s)):
            flush()
            break
        if not in_sec:
            continue
        if cols is None:
            found = _find_dynamic_columns(ln, col_specs, required_keys=["sor", "olvasat"])
            if found:
                cols = found
            continue
        if not s:
            continue
        cells = _slice_named_columns(ln, cols)
        c0 = cells.get("sor", "")
        c1 = cells.get("olvasat", "")
        if c0 in known_keys:
            flush()
            cur_key = [c0]
            cur_val = [c1]
        elif cur_key:
            if c0:
                cur_key.append(c0)
            if c1:
                cur_val.append(c1)
    flush()
    return out


def _parse_levels_table(lines: List[str]) -> Tuple[List[LevelRow], str]:
    levels: List[LevelRow] = []
    thresholds_lines: List[str] = []
    in_sec = False
    in_note = False
    cols: Optional[List[Tuple[str, int]]] = None
    cur: Optional[Dict[str, List[str]]] = None

    col_specs = [
        ("szint", r"\bSzint\b"),
        ("cimke", r"\bCímke\b"),
        ("tav", r"Táv\.?|Távolság"),
        ("mai_gex", r"Mai\s+GEX"),
        ("terkep", r"Térkép"),
        ("ugyfelek", r"Ügyfelek"),
        ("valtozas", r"Változás"),
    ]

    def flush():
        nonlocal cur
        if not cur:
            return
        strike_raw = _join_wrapped_lines(cur.get("szint", []))
        m_rng = re.match(r"^(\d{4,5})\s*[–−-]\s*(\d{4,5})$", strike_raw)
        m_one = re.match(r"^(\d{4,5})$", strike_raw)
        if m_rng:
            lo, hi = float(m_rng.group(1)), float(m_rng.group(2))
            if lo > hi:
                lo, hi = hi, lo
        elif m_one:
            lo = hi = float(m_one.group(1))
        else:
            cur = None
            return

        today_raw = _join_wrapped_lines(cur.get("mai_gex", []))
        today_live = None
        today_live_time = None
        m_live = re.search(r"\((\d{2}:\d{2}):\s*([+-−–]?\d+(?:,\d+)?)\)", today_raw)
        if m_live:
            today_live_time = m_live.group(1)
            today_live = _parse_hu_float(m_live.group(2))
        today_base_str = re.sub(r"\([^)]*\)", "", today_raw)
        today_gex = _parse_hu_float(today_base_str)

        map_raw = _join_wrapped_lines(cur.get("terkep", []))
        map_gex = _parse_hu_float(map_raw)

        row = LevelRow(
            strike_label=strike_raw,
            low=lo,
            high=hi,
            label_text=_join_wrapped_lines(cur.get("cimke", [])),
            dist_text=_join_wrapped_lines(cur.get("tav", [])),
            today_gex=today_gex,
            today_gex_live=today_live,
            today_gex_live_time=today_live_time,
            today_gex_raw=today_raw,
            map_gex=map_gex,
            map_gex_raw=map_raw,
            customers=_join_wrapped_lines(cur.get("ugyfelek", [])),
            change_text=_join_wrapped_lines(cur.get("valtozas", [])),
        )
        _classify_level(row)
        levels.append(row)
        cur = None

    for ln in lines:
        s = ln.strip()
        if re.match(r"^(?:\d+\.\s*)?Szintek\b", s, re.I):
            in_sec = True
            in_note = False
            continue
        if in_sec and (
            re.match(r"^(?:\d+\.\s*)?Playbookok\b", s, re.I)
            or _is_major_section_header(s)
        ):
            flush()
            break
        if not in_sec:
            continue
        if s.startswith("Nem kicsi küszöb:"):
            flush()
            in_note = True
            thresholds_lines.append(s)
            continue
        if in_note:
            if s:
                thresholds_lines.append(s)
            continue

        # Oldaltörésnél ismétlődő táblázat-fejléc (rugalmas oszlopokkal)
        found = _find_dynamic_columns(ln, col_specs, required_keys=["szint", "cimke", "mai_gex"])
        if found:
            flush()
            cols = found
            continue
        if cols is None or not s:
            continue

        cells = _slice_named_columns(ln, cols)
        if re.match(r"^\d{4,5}", cells.get("szint", "")):
            flush()
            cur = {k: [v] if v else [] for k, v in cells.items()}
        elif cur is not None:
            for k, v in cells.items():
                if v:
                    cur.setdefault(k, []).append(v)

    flush()
    return levels, _norm_spaces(" ".join(thresholds_lines))


def _parse_playbooks_table(lines: List[str]) -> List[PlaybookRow]:
    pbs: List[PlaybookRow] = []
    in_sec = False
    cols: Optional[List[Tuple[str, int]]] = None
    cur: Optional[Dict[str, List[str]]] = None

    col_specs = [
        ("code", r"\bPB\b"),
        ("nev", r"\bNév\b"),
        ("ha", r"\bHa\b"),
        ("megerosites", r"Megerősítés"),
        ("trade", r"\bTrade\b"),
        ("kovetkezo", r"Következő\s+szint|Következő|Cél"),
        ("ervenytelen", r"Érvénytelen"),
        ("modositok", r"Módosítók"),
    ]

    def flush():
        nonlocal cur
        if not cur:
            return
        code = _join_wrapped_lines(cur.get("code", []))
        if re.fullmatch(r"[A-Z]", code):
            pb = PlaybookRow(
                code=code,
                name=_join_wrapped_lines(cur.get("nev", [])),
                condition_ha=_join_wrapped_lines(cur.get("ha", [])),
                confirmation=_join_wrapped_lines(cur.get("megerosites", [])),
                trade_raw=_join_wrapped_lines(cur.get("trade", [])),
                direction="NEUTRAL",
                next_level_text=_join_wrapped_lines(cur.get("kovetkezo", [])),
                invalidation_text=_join_wrapped_lines(cur.get("ervenytelen", [])),
                modifiers=_join_wrapped_lines(cur.get("modositok", [])),
            )
            _enrich_playbook(pb)
            pbs.append(pb)
        cur = None

    for ln in lines:
        s = ln.strip()
        if re.match(r"^(?:\d+\.\s*)?Playbookok\b", s, re.I):
            in_sec = True
            continue
        if in_sec and (_is_major_section_header(s)):
            flush()
            break
        if not in_sec:
            continue
        if cols is None:
            found = _find_dynamic_columns(ln, col_specs, required_keys=["nev", "ha", "trade"])
            if found:
                # Ha nincs külön 'PB' fejléc, a kód oszlop (A, B, C, D) a 0. indextől a 'Név'-ig tart
                if not any(k == "code" for k, _ in found):
                    found = [("code", 0)] + found
                cols = found
            continue
        if not s:
            continue
        cells = _slice_named_columns(ln, cols)
        if re.fullmatch(r"[A-Z]", cells.get("code", "")):
            flush()
            cur = {k: [v] if v else [] for k, v in cells.items()}
        elif cur is not None:
            for k, v in cells.items():
                if v:
                    cur.setdefault(k, []).append(v)

    flush()
    return pbs
