"""Shared, layout-agnostic extraction & normalization helpers for universal bill processing."""

from collections import Counter
import re
from typing import Optional


# Common Indian logistics, company, and city words often glued by OCR
# Note: Put STORES/STORE/STATIONERS/SUPPLIERS ahead of PAPERS so 'PAPERSTORES' splits as 'PAPER STORES', not 'PAPERS TORES'.
_RAW_SPLIT_WORDS = [
    "CORPORATION", "ENTERPRISES", "INDUSTRIES", "DISTRIBUTORS", "AGENCIES",
    "STATIONERS", "CONVERTERS", "CONVERTER", "PACKAGING", "PRINTFORMS",
    "MARKETING", "TRADING", "SUPPLIERS", "MERCHANTS", "PUBLISHERS",
    "PRINTERS", "BINDING", "BINDERS", "OFFSET", "COTTAGE", "INDUSTRY",
    "PRODUCTS", "SERVICES", "SOLUTIONS", "LOGISTICS", "LIMITED", "PRIVATE",
    "STORES", "TRADERS", "VENTURES", "COMPANY", "PREMIER", "WEDDING",
    "RETAILS", "SYSTEMS", "IMPEX", "IMPORT", "EXPORT", "STORE", "CARDS", "MATCH",
    "BOARDS", "FORMS", "PAPER", "PAPERS", "MART", "FINE", "ARTS",
    "STAR", "PVT", "LTD",
    "BUILDING", "STREET", "AVENUE", "NAGAR", "COLONY", "GODOWN", "ESTATE",
    "MAIN", "ROAD", "FLOOR", "GROUND", "NEWTHARGUPET", "THARGUPET",
    "BANGALORE", "BENGALURU", "CHENNAI", "MADURAI", "COIMBATORE", "SALEM",
    "TIRUNELVELI", "PALLIPALAYAM", "ERODE", "TRICHY", "TIRUCHIRAPALLI",
    "HYDERABAD", "NAVI", "MUMBAI", "KOLKATA", "AHMEDABAD", "PUNE", "DELHI",
    "KOCHI", "COCHIN", "CALICUT", "SILIGURI", "VELLORE", "TIRUPUR", "HOSUR",
    "SIVAKASI", "HUBLI", "BELGAUM", "MYSORE", "MANGALORE", "NAGERCOIL",
    "TUTICORIN", "KARUR", "CHENGALPATTU", "KOVILPATTI", "KARNATAKA", "TAMILNADU",
]
# Stable descending sort by length (preserves declaration priority on equal lengths, e.g. STORES before PAPERS)
COMMON_SPLIT_WORDS = sorted(_RAW_SPLIT_WORDS, key=len, reverse=True)

DEST_CITY_LIST = [
    "NAVI MUMBAI", "BANGALORE", "BENGALURU", "CHENNAI", "MADURAI", "COIMBATORE",
    "SALEM", "TIRUNELVELI", "PALLIPALAYAM", "ERODE", "TRICHY", "TIRUCHIRAPALLI",
    "HYDERABAD", "MUMBAI", "KOLKATA", "AHMEDABAD", "PUNE", "DELHI", "KOCHI",
    "COCHIN", "CALICUT", "SILIGURI", "VELLORE", "TIRUPUR", "HOSUR", "SIVAKASI",
    "HUBLI", "BELGAUM", "MYSORE", "MANGALORE", "NAGERCOIL", "TUTICORIN",
    "KARUR", "CHENGALPATTU", "KOVILPATTI", "SULTANPET",
]


def split_glued_words(text: str) -> str:
    """Separates glued uppercase OCR tokens using camelCase transitions and domain vocabulary."""
    if not text:
        return ""
    s = re.sub(r"\s+", " ", str(text)).strip()
    # Split alpha-digit boundaries cleanly where helpful (e.g. '4THMAIN' -> '4TH MAIN', 'NO5' -> 'NO 5')
    s = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s)
    s = re.sub(r"\b(NO|OLD|NEW)(\d)", r"\1 \2", s, flags=re.I)
    s = re.sub(r"(\d+(?:ST|ND|RD|TH))([A-Z])", r"\1 \2", s, flags=re.I)

    # Split known dictionary words inside glued tokens >= 10 uppercase chars without breaking longer atomic words
    split_word_set = {w.upper() for w in COMMON_SPLIT_WORDS}
    out_tokens = []
    for tok in s.split(" "):
        clean_t = tok
        if len(clean_t) >= 10 and re.search(r"[A-Za-z]{8,}", clean_t):
            for word in COMMON_SPLIT_WORDS:
                sub_parts = []
                for part in clean_t.split(" "):
                    if not part or part.upper() in split_word_set:
                        sub_parts.append(part)
                        continue
                    part_split = re.sub(
                        r"(?i)(?<=[A-Za-z0-9])(" + re.escape(word) + r")(?=[A-Za-z0-9\s]|$)",
                        r" \1",
                        part,
                    )
                    part_split = re.sub(
                        r"(?i)(?:^|(?<=\s))(" + re.escape(word) + r")(?=[A-Za-z])",
                        r"\1 ",
                        part_split,
                    )
                    sub_parts.append(part_split)
                clean_t = " ".join(p for p in sub_parts if p)
        out_tokens.append(clean_t)
    return re.sub(r"\s{2,}", " ", " ".join(out_tokens)).strip()


def extract_consignor_and_from(
    text: str,
    default_consignor: Optional[str] = None,
    default_from: Optional[str] = None,
) -> tuple[Optional[str], Optional[str]]:
    """Extracts Consignor company and From origin city generically from invoice/despatch headers."""
    if not text:
        return default_consignor, default_from

    consignor_val: Optional[str] = None
    from_val: Optional[str] = None

    # 1. Explicit Seshasayee Erode / Tirunelveli detection while keeping full support for arbitrary mills
    low = re.sub(r"\s+", " ", text).lower()
    if re.search(r"seshasay[ea]{1,2}|seshsavee|\bspbltd\b|\bspb\s+ltd", low):
        if "tirunelveli" in low or "elanthaikulam" in low or "mukkudal" in low or "627601" in low or "trunelveli" in low:
            return "Seshasayee Paper and Boards Ltd, Tirunelveli", "Tirunelveli"
        return "Seshasayee Paper and Boards Ltd, Erode", "Pallipalayam"

    # 2. Sun Paper Mill
    if "sun paper" in low or "cheranmahadevi" in low:
        return "Sun Paper Mill", "Cheranmahadevi"

    # 3. Generic transporter / third-party supplier header extraction
    for pat in (
        r"(?:consignor(?:'s)?\s*(?:name)?(?:\s*&\s*address)?|supplier\s*name|dispatch(?:ed)?\s*from|supply\s*from)[:\s]+([^\n\r]{4,90})",
        r"^([A-Z][A-Za-z0-9&\s.,\-]{3,70}(?:LIMITED|LTD|MILLS|INDUSTRIES|PAPERS?|PACKAGING|ENTERPRISES|CORPORATION))\b",
    ):
        m = re.search(pat, text, re.IGNORECASE | re.MULTILINE)
        if m:
            cand = split_glued_words(m.group(1).strip(" :-,\t."))
            cand_up = cand.upper()
            if (
                len(cand) >= 4
                and not any(bad in cand_up for bad in ("CT LOGISTICS", "TRANSPORT COPY", "CONSIGNEE", "BILL TO", "SHIP TO", "GSTIN"))
            ):
                consignor_val = cand
                break

    # 4. Generic origin city extraction from 'From:' or 'Factory:' or Despatch header line
    m_from = re.search(
        r"(?:\bfrom\b|\bdispatch(?:ed)?\s*from\b|\bfactory\b)[:\s]+([^\n\r]{3,80})",
        text,
        re.IGNORECASE,
    )
    if m_from:
        f_txt = m_from.group(1)
        m_city = re.search(
            r"\b(" + "|".join(re.escape(c) for c in DEST_CITY_LIST) + r")\b",
            f_txt,
            re.IGNORECASE,
        )
        if m_city:
            from_val = " ".join(w.capitalize() for w in m_city.group(1).split())
        else:
            toks = [w.strip(" ,.-") for w in f_txt.split() if w.strip(" ,.-") and not any(ch.isdigit() for ch in w)]
            if toks and toks[0].lower() not in ("logistics", "solutions", "limited", "ltd"):
                from_val = toks[0].capitalize()

    # 5. Universal fallback for any unseen Indian GST invoice layout: parse Seller block before Bill To / Buyer
    if not consignor_val or not from_val:
        seller_section = re.split(
            r"(?i)\b(?:bill\s*to|ship\s*to|consignee|buyer(?:'s)?\s*(?:name)?|receiver)\b",
            text,
            maxsplit=1,
        )[0]
        gst_m = re.search(
            r"\b(\d{2})[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b",
            seller_section,
        )
        if gst_m:
            lines_above = [ln.strip() for ln in seller_section[: gst_m.start()].splitlines() if ln.strip()]
            if not consignor_val:
                for cand_ln in reversed(lines_above[-6:]):
                    up = cand_ln.upper()
                    if any(
                        skip in up
                        for skip in (
                            "TAX INVOICE", "ORIGINAL", "DUPLICATE", "TRIPLICATE",
                            "TRANSPORT COPY", "GSTIN", "INVOICE NO", "DATE",
                            "CT LOGISTICS", "E-WAY BILL", "EWAY BILL",
                        )
                    ):
                        continue
                    cleaned = split_glued_words(re.sub(r"^(?:M/S\.?|FROM)\s*[:.]*\s*", "", cand_ln, flags=re.I).strip(" :-,"))
                    if len(cleaned) >= 4 and re.search(r"[A-Za-z]{3,}", cleaned):
                        consignor_val = cleaned
                        break
            if not from_val:
                seller_tail = seller_section[: gst_m.end() + 200]
                m_scity = re.search(
                    r"\b(" + "|".join(re.escape(c) for c in DEST_CITY_LIST) + r")\b",
                    seller_tail,
                    re.I,
                )
                if m_scity:
                    from_val = " ".join(w.capitalize() for w in m_scity.group(1).split())

    return (consignor_val or default_consignor), (from_val or default_from)


def repair_lr_by_series(
    lr_values: list[Optional[str]],
) -> list[tuple[Optional[str], bool, Optional[str]]]:
    """Detects single-digit OCR flips against a sheet's dominant 5-digit LR prefix series.

    Only proposes repairs when >= 2 other LRs on the same truck/sheet independently share
    the same 2-digit prefix; preserves an explicit audit note and marks needs_review=True.
    """
    valid_5 = [
        str(v).strip()
        for v in lr_values
        if v and str(v).strip().isdigit() and len(str(v).strip()) == 5
    ]
    if len(valid_5) < 2:
        return [(v, False, None) for v in lr_values]

    prefix2_counts = Counter(v[:2] for v in valid_5)
    top_p2, top_p2_cnt = prefix2_counts.most_common(1)[0]
    prefix3_counts = Counter(v[:3] for v in valid_5 if v.startswith(top_p2))
    top_p3, top_p3_cnt = prefix3_counts.most_common(1)[0]

    # Single-digit OCR visual similarity map (only applied when strongly corroborated by sheet series)
    CONFUSIONS = {
        "2": ("3",),
        "3": ("2", "8"),
        "6": ("3", "8"),
        "8": ("3", "6", "9"),
        "9": ("8", "0"),
        "0": ("8", "6", "9"),
        "1": ("7", "4"),
        "5": ("3", "6"),
    }

    out: list[tuple[Optional[str], bool, Optional[str]]] = []
    for raw in lr_values:
        if not raw:
            out.append((raw, False, None))
            continue
        s = str(raw).strip()
        if not s.isdigit() or top_p2_cnt < 2:
            out.append((raw, False, None))
            continue

        # Already fits the sheet's dominant series
        if s.startswith(top_p2) and len(s) == 5:
            out.append((s, False, None))
            continue

        # Case 1: 4 digits missing leading series digit (e.g. '8695' -> '36985' when series is '369xx', or '6788' -> '36788')
        if len(s) == 4 and top_p3_cnt >= 2:
            # Test inserting top_p3[0] at position 0 (e.g. '6985' -> '36985')
            cand_ins = f"{top_p3[0]}{s}"
            if cand_ins.startswith(top_p3):
                out.append((cand_ins, True, f"check LR number (repaired '{s}' -> '{cand_ins}' to match {top_p3}xx series)"))
                continue
            # Test transposition '8695' -> '36985' if top_p3 == '369' and {'6','9'} are present
            if s[1:3] == top_p3[1:] and s[0] in ("8", "3", "6"):
                cand_tr = f"{top_p3}{s[0]}{s[3]}"
                out.append((cand_tr, True, f"check LR number (repaired '{s}' -> '{cand_tr}' to match {top_p3}xx series)"))
                continue

        # Case 2: 5 digits with single OCR digit flip in prefix or swapped digits (e.g. '26785' -> '36785', '68298' -> '36789')
        if len(s) == 5:
            repaired = None
            if top_p3_cnt >= 2 and not s.startswith(top_p2):
                # Try replacing first digit from visual confusion map
                if s[0] in CONFUSIONS and any(c == top_p3[0] for c in CONFUSIONS[s[0]]) and s[1:3] == top_p3[1:]:
                    repaired = f"{top_p3}{s[3:]}"
                elif abs(int(s[:3]) - int(top_p3)) > 15 and s[0] in CONFUSIONS.get(top_p3[0], ()) + ("6", "2"):
                    # Wait: only repair 1-digit prefix flip when suffix isn't completely unrelated
                    if s[1] == top_p3[1] and s[2] in CONFUSIONS.get(top_p3[2], ()) + (top_p3[2],):
                        repaired = f"{top_p3}{s[3:]}"
            elif len(valid_5) >= 2 and not s.startswith(top_p2):
                if s[0] in CONFUSIONS and top_p2[0] in CONFUSIONS[s[0]] and s[1] == top_p2[1]:
                    repaired = f"{top_p2}{s[2:]}"

            if repaired and repaired.isdigit() and len(repaired) == 5:
                out.append((repaired, True, f"check LR number (repaired '{s}' -> '{repaired}' to match {top_p2}xxx series)"))
                continue

        out.append((raw, False, None))
    return out
