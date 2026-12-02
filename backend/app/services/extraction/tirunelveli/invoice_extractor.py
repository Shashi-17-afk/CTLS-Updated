import re
from typing import Optional

from backend.app.schemas.document import OCRLineResult
from backend.app.schemas.extraction import ExtractedField, MaterialInvoiceData
from backend.app.services.extraction.common_utils import extract_consignor_and_from
from backend.app.services.extraction.tirunelveli.lr_normalizer import LRNormalizer
from backend.app.services.extraction.tirunelveli.party_normalizer import PartyNameNormalizer


class MaterialInvoiceExtractor:
    """Extracts raw fields from Tirunelveli Material Invoices ('Tax Invoice - Transport Copy')."""

    @classmethod
    def extract(
        cls,
        text: str,
        page_number: int,
        bounding_boxes: Optional[list[OCRLineResult]] = None,
    ) -> MaterialInvoiceData:
        lines = [line.strip() for line in text.splitlines() if line.strip()]

        def find_box(pattern: str) -> Optional[list[list[float]]]:
            if not bounding_boxes:
                return None
            for item in bounding_boxes:
                if re.search(pattern, item.text, re.IGNORECASE):
                    return item.box
            return None

        # Strip phone/contact header strings before scanning for 10-digit invoice numbers
        text_no_phones = re.sub(
            r"(?:ph|phone|mob|tel|fax|91\))[:\s()\-]*\d{8,12}\b",
            " ",
            text,
            flags=re.IGNORECASE,
        )

        # 1. Invoice Number (supports e.g. 2250123456, 2260604248, or multi-line after 'Invoice No:')
        inv_no_match = re.search(
            r"(?:invoice\s*(?:number|no)\.?|inv\s*no\.?)[:\s]*(?:(?:inv\.?\s*)?date[:\s]*\d{1,2}[-/\.]\d{1,2}[-/\.]\d{2,4})?[:\s\r\n]*([12]\d{9})\b",
            text_no_phones,
            re.IGNORECASE,
        )
        if not inv_no_match:
            inv_no_match = re.search(
                r"\b(225\d{7}|226\d{7}|216\d{7}|125\d{7}|126\d{7}|[12]\d{9})\b",
                text_no_phones,
            )
        if not inv_no_match:
            inv_no_match = re.search(
                r"(?:invoice\s*(?:number|no)\.?|inv\s*no\.?)[:\s]*[\r\n\s]*([A-Za-z0-9/_-]*\d[A-Za-z0-9/_-]{3,})\b",
                text_no_phones,
                re.IGNORECASE,
            )
        inv_no_str = inv_no_match.group(1) if inv_no_match else "UNKNOWN_INV"
        inv_field = ExtractedField[str](
            value=inv_no_str,
            raw_text=inv_no_match.group(0) if inv_no_match else None,
            confidence=0.98 if inv_no_match else 0.40,
            bounding_box=find_box(r"[12]2[56]\d{7}|[12]\d{9}"),
            source_page=page_number,
            is_ambiguous=inv_no_match is None,
            flag_reason="Invoice number not detected with high confidence" if not inv_no_match else None,
        )

        # 2. Invoice Date
        date_str = cls._parse_date(text) or "UNKNOWN_DATE"
        date_field = ExtractedField[str](
            value=date_str,
            raw_text=date_str,
            confidence=0.95 if date_str != "UNKNOWN_DATE" else 0.40,
            bounding_box=find_box(r"\d{2}[-/\.]\d{2}[-/\.]\d{2,4}"),
            source_page=page_number,
            is_ambiguous=date_str == "UNKNOWN_DATE",
            flag_reason="Invoice date missing or unreadable" if date_str == "UNKNOWN_DATE" else None,
        )

        # 3. Vehicle Number (e.g. vehicle plate, TN 33 AB 1234)
        veh_match = re.search(
            r"(?:vehicle(?:\s*registration|\s*no)?\.?[:\s]*|truck\s*no\.?[:\s]*|\b)([A-Z]{2}\s*\d{1,2}\s*[A-Z]{1,2}\s*\d{4})\b",
            text,
            re.IGNORECASE,
        )
        veh_clean = LRNormalizer.normalize_truck_plate(veh_match.group(1)) if veh_match else "UNKNOWN_VEHICLE"
        veh_field = ExtractedField[str](
            value=veh_clean,
            raw_text=veh_match.group(0) if veh_match else None,
            confidence=0.96 if veh_match else 0.40,
            bounding_box=find_box(r"[A-Z]{2}\s*\d{2}\s*[A-Z]{1,2}\s*\d{4}"),
            source_page=page_number,
            is_ambiguous=veh_match is None,
            flag_reason="Vehicle plate number missing on invoice" if not veh_match else None,
        )

        # 4. Printed LR Number (e.g., LR No: 019427, ERD-LR-2026-019427, or 38088 across adjacent lines)
        lr_text_safe = LRNormalizer.mask_non_lr_numbers(text)
        lr_match = re.search(
            r"(?:\blr\s*(?:number|no|#)?\.?[:\s]+|\blorry\s*receipt\s+(?:number|no|#)\.?[:\s]+|\bconsignment\s*note\s+(?:number|no|#)\.?[:\s]+)[\r\n\s]*([A-Za-z0-9/_-]{4,25})\b",
            lr_text_safe,
            re.IGNORECASE,
        )
        if lr_match:
            cand_lr = lr_match.group(1).strip()
            if (
                not any(ch.isdigit() for ch in cand_lr)
                or re.match(r"^[A-Z]{2}\d{1,2}[A-Z]{1,2}\d{4}$", cand_lr, re.I)
            ):
                lr_match = None
        if not lr_match:
            # Look near LRNo / Date&TimeofRemoval block where vehicle+EWB appear before the 5-6 digit LR
            lr_match = re.search(
                r"(?:lr\s*(?:/|\s*)?transport|lr\s*no|lorry\s*receipt)[\s\S]{0,140}?\b(0\d{5}|[1-9]\d{4})\b",
                lr_text_safe,
                re.IGNORECASE,
            )

        lr_field = (
            LRNormalizer.normalize(
                raw_text=lr_match.group(1),
                source_page=page_number,
                confidence=0.95,
                bounding_box=find_box(r"\blr\b|\blorry\s*receipt\b"),
            )
            if lr_match
            else None
        )

        # 5. E-Way Bill Number (12 digits, excluding phone prefixes like (91)9791688088)
        ewb_match = re.search(
            r"(?:ewb(?:\s*no)?\.?[:\s]*|e-?way\s*bill\s*no\.?[:\s]*)[\r\n\s]*(\d{12})\b",
            text_no_phones,
            re.IGNORECASE,
        )
        if not ewb_match:
            ewb_match = re.search(r"\b([1-8]\d{11})\b", text_no_phones)
        ewb_field = (
            ExtractedField[str](
                value=ewb_match.group(1),
                raw_text=ewb_match.group(0),
                confidence=0.97,
                bounding_box=find_box(r"\d{12}"),
                source_page=page_number,
            )
            if ewb_match
            else None
        )

        # 6. Bill To Party & 7. Ship To Party (2D spatial column extraction with regex fallback)
        def _clean_party_tokens(raw_txt: str) -> str:
            s = re.sub(r"\bGSTE-?\s*INVOICE\s*IRN\b", "", raw_txt, flags=re.I)
            s = re.sub(r"\b(?:Bill|Ship)\s*To\s*:?", "", s, flags=re.I)
            s = re.sub(r"\b\d{3,4}[/_]?(?:[I1]?[A-Z]\d{4,6})\b", "", s)
            s = re.sub(r"\b[I1]?[A-Z]\d{4,6}\b", "", s)
            s = re.sub(r"^\d{3,5}$", "", s.strip())
            return re.sub(r"\s{2,}", " ", s).strip(" :-,\t")

        bill_to_text = ""
        ship_to_text = ""
        if bounding_boxes:
            page_w = max((p[0] for it in bounding_boxes for p in (it.box or [])), default=1200.0)
            bill_hdr_y = None
            ship_hdr_y = None
            for it in bounding_boxes:
                tl = it.text.lower()
                ym = sum(p[1] for p in it.box) / 4.0 if it.box else 0.0
                if re.search(r"\b(?:bill\s*to|buyer)\b", tl):
                    bill_hdr_y = ym if bill_hdr_y is None else min(bill_hdr_y, ym)
                if re.search(r"\bship\s*to\b", tl):
                    ship_hdr_y = ym if ship_hdr_y is None else min(ship_hdr_y, ym)

            if bill_hdr_y is not None or ship_hdr_y is not None:
                anchor_y = min(y for y in (bill_hdr_y, ship_hdr_y) if y is not None)
                stop_y = 999999.0
                for it in bounding_boxes:
                    tl = it.text.lower()
                    ym = sum(p[1] for p in it.box) / 4.0 if it.box else 0.0
                    # Evaluate stop_y strictly AFTER finding anchor_y so header 'GSTIN of Supplier' never triggers stop_y
                    if ym > (anchor_y + 25.0) and re.search(
                        r"\b(?:gstin|pan\s*no|dc\s*no|oa\s*no|payment\s*mode|vehicle\s*no|product\s*code)\b",
                        tl,
                    ):
                        stop_y = min(stop_y, ym)

                top_y = anchor_y - 2.0
                mid_x = page_w * 0.42
                left_lines = []
                right_lines = []
                for it in sorted(bounding_boxes, key=lambda x: (sum(p[1] for p in x.box) / 4.0 if x.box else 0.0)):
                    if not it.box:
                        continue
                    ym = sum(p[1] for p in it.box) / 4.0
                    xm = sum(p[0] for p in it.box) / 4.0
                    if top_y < ym < stop_y:
                        raw_txt = it.text.strip()
                        if "shipto" in raw_txt.lower().replace(" ", ""):
                            parts = re.split(r"ship\s*to\s*:?", raw_txt, maxsplit=1, flags=re.I)
                            l_clean = _clean_party_tokens(parts[0])
                            r_clean = _clean_party_tokens(parts[1]) if len(parts) > 1 else ""
                            if l_clean:
                                left_lines.append(l_clean)
                            if r_clean:
                                right_lines.append(r_clean)
                            continue
                        txt = _clean_party_tokens(raw_txt)
                        if not txt or re.match(r"^(?:\d{6}|IRN|DIRECT)$", txt, re.I):
                            continue
                        if xm < mid_x:
                            left_lines.append(txt)
                        else:
                            right_lines.append(txt)
                if left_lines:
                    bill_to_text = PartyNameNormalizer.normalize(" ".join(left_lines[:5]))
                if right_lines:
                    ship_to_text = PartyNameNormalizer.normalize(" ".join(right_lines[:6]))

        bill_to_match = re.search(
            r"(?:\bbill\s*to|\bbuyer)(?:[:\.-]|\s*[\r\n]+)\s*([^\n\r]+)",
            text,
            re.IGNORECASE,
        )
        if not bill_to_text:
            raw_b = _clean_party_tokens(bill_to_match.group(1).strip()) if bill_to_match else ""
            bill_to_text = PartyNameNormalizer.normalize(raw_b) if raw_b else "UNKNOWN_BILL_TO"
        bill_to_field = ExtractedField[str](
            value=bill_to_text,
            raw_text=bill_to_match.group(0) if bill_to_match else bill_to_text,
            confidence=0.92 if bill_to_text != "UNKNOWN_BILL_TO" else 0.40,
            bounding_box=find_box(r"bill\s*to"),
            source_page=page_number,
        )

        # 7. Ship To Party
        ship_to_match = re.search(
            r"(?:delivery\s*point|destination|ship\s*to(?:\s*/\s*delivery)?)(?:[:\.-]|\s*[\r\n]+)\s*([^\n\r]+)",
            text,
            re.IGNORECASE,
        )
        if not ship_to_text:
            raw_s = _clean_party_tokens(ship_to_match.group(1).strip()) if ship_to_match else ""
            ship_to_text = PartyNameNormalizer.normalize(raw_s) if raw_s else bill_to_text
        ship_to_field = ExtractedField[str](
            value=ship_to_text,
            raw_text=ship_to_match.group(0) if ship_to_match else ship_to_text,
            confidence=0.92 if ship_to_text and ship_to_text != "UNKNOWN_BILL_TO" else 0.40,
            bounding_box=find_box(r"ship\s*to"),
            source_page=page_number,
        )

        # 8. Packages Description & Count
        pkg_count = 0
        pkg_desc = "0 packages"

        # Pattern A: Labeled Packages with specific unit (e.g. "Packages: 29 reels", "Total: 120 bales")
        unit_m = re.search(
            r"(?:total\s*(?:package\s*count|packages?|qty)|no\.?\s*of\s*packages?|package\s*count|packages?)[:\s]*[\r\n\s]*(\d+)\s*(reels?|bales?|bundles?|units?|packs?|boxes?|cartons?)\b",
            text,
            re.IGNORECASE,
        )
        if unit_m:
            pkg_count = int(unit_m.group(1))
            pkg_desc = f"{pkg_count} {unit_m.group(2).lower()}"
        else:
            # Pattern B: Labeled Total Packages header without immediate unit (e.g. "Total package count: 340", "Total packages: 100")
            lbl_match = re.search(
                r"(?:total\s*(?:package\s*count|packages?|qty)|no\.?\s*of\s*packages?|package\s*count|packages?)[:\s]*[\r\n\s]*(?:[^\d\n\r]*[\r\n\s]+)?(\d+)\b",
                text,
                re.IGNORECASE,
            )
            table_unit_m = re.search(
                r"\b\d+\s*(reels?|bales?|bundles?|units?|packs?|boxes?|cartons?)\b",
                text,
                re.IGNORECASE,
            )
            unit_name = table_unit_m.group(1).lower() if table_unit_m else "packages"

            if lbl_match:
                pkg_count = int(lbl_match.group(1))
                pkg_desc = f"{pkg_count} {unit_name}"
            elif table_unit_m:
                # Pattern C: Table quantity column alone
                pkg_count = int(re.search(r"\b(\d+)", table_unit_m.group(0)).group(1))
                pkg_desc = f"{pkg_count} {unit_name}"

        spb_total_net = None
        if pkg_count == 0:
            # SPB Tirunelveli invoice table Total row: "Total: 93 279 5049.90" (Bundles, Reams, Net Wt) or "Total: 63 23276.00" (Reels, Net Wt)
            m_spb_3 = re.search(r"\bTotal\s*[:\s]\s*(\d{1,4})\s+(\d{1,5})\s+([\d,]+\.\d{2})\b", text, re.I)
            m_spb_2 = re.search(r"\bTotal\s*[:\s]\s*(\d{1,4})\s+([\d,]+\.\d{2})\b", text, re.I)
            has_reams_hdr = bool(re.search(r"\bReams?\b|Ream\s*Wt", text, re.I))
            if m_spb_3:
                c1 = int(m_spb_3.group(1))
                w3 = float(m_spb_3.group(3).replace(",", ""))
                if 0 < c1 < 5000 and 100.0 <= w3 < 40000.0:
                    pkg_count = c1
                    pkg_desc = f"{pkg_count} {'bundles' if has_reams_hdr else 'reels'}"
                    spb_total_net = w3
            elif m_spb_2:
                c1 = int(m_spb_2.group(1))
                w2 = float(m_spb_2.group(2).replace(",", ""))
                if 0 < c1 < 5000 and 100.0 <= w2 < 40000.0:
                    pkg_count = c1
                    pkg_desc = f"{pkg_count} {'bundles' if has_reams_hdr else 'reels'}"
                    spb_total_net = w2
            if pkg_count == 0:
                # Fallback: sum SPB table body rows ending with "<count> [<reams>] <net_wt.xx> <lot_no>"
                row_pkgs = re.findall(
                    r"(?:WHITE|GREY|CREAM|NATURAL)\s+\d{2,3}\s+[\d.]*\s*[Xx]\s*[\d.]+\s+[\d.]+\s+(\d{1,4})\s+(?:\d{1,5}\s+)?([\d,]+\.\d{2})\s+\d{7,}",
                    text,
                    re.I,
                )
                if row_pkgs:
                    pkg_count = sum(int(rp[0]) for rp in row_pkgs)
                    pkg_desc = f"{pkg_count} {'bundles' if has_reams_hdr else 'reels'}"
                    spb_total_net = round(sum(float(rp[1].replace(",", "")) for rp in row_pkgs), 2)

        pkg_desc_field = ExtractedField[str](
            value=pkg_desc,
            raw_text=pkg_desc,
            confidence=0.92 if pkg_count > 0 else 0.40,
            source_page=page_number,
        )
        pkg_count_field = ExtractedField[int](
            value=pkg_count,
            raw_text=str(pkg_count),
            confidence=0.92 if pkg_count > 0 else 0.40,
            source_page=page_number,
        )

        # 9. Gross Weight (Governing Weight) & Net Weight
        gross_match = re.search(
            r"(?:gross\s*wt|gross\s*weight)(?:\s*\([k1][g38s]{1,2}\)|\.)?[:\s]*[\r\n\s]*([\d,]+\.\d{2})",
            text,
            re.IGNORECASE,
        )
        if not gross_match:
            # Interleaved Gross Weight and Freight Amount in OCR reading order
            gross_match = re.search(
                r"(?:gross\s*wt|gross\s*weight)[^\n\r]*[\r\n\s]*(?:freight\s*(?:amount)?)[^\n\r]*[\r\n\s]*([\d,]+\.\d{2})",
                text,
                re.IGNORECASE,
            )
        if not gross_match:
            # Preceding number before Gross Weight header (due to multi-column OCR reading order)
            gross_match = re.search(
                r"([\d,]+\.\d{2})[\r\n\s]+(?:gross\s*wt|gross\s*weight)",
                text,
                re.IGNORECASE,
            )

        gross_wt = (
            float(gross_match.group(1).replace(",", ""))
            if gross_match
            else 0.0
        )

        net_match = re.search(
            r"(?:net\s*wt|net\s*weight)(?:\s*\([k1][g38s]{1,2}\)|\.)?[:\s]*[\r\n\s]*([\d,]+\.\d{2})",
            text,
            re.IGNORECASE,
        )
        net_wt = (
            float(net_match.group(1).replace(",", ""))
            if net_match
            else (spb_total_net if spb_total_net is not None else gross_wt)
        )

        # Fallback: if gross_wt is 0.0, select candidate weight decimal in goods range [500 kg, 40000 kg]
        if gross_wt == 0.0:
            candidate_wts = [float(x.replace(",", "")) for x in re.findall(r"\b(\d{4,5}\.\d{2})\b", text) if 500.0 <= float(x.replace(",", "")) < 40000.0]
            if candidate_wts:
                gross_wt = max(candidate_wts)
                if net_wt == 0.0:
                    net_wt = min(candidate_wts)

        if gross_wt == 0.0 and net_wt > 0.0:
            gross_wt = net_wt

        gross_field = ExtractedField[float](
            value=gross_wt,
            raw_text=gross_match.group(0) if gross_match else None,
            confidence=0.95 if gross_wt > 0.0 else 0.30,
            bounding_box=find_box(r"gross\s*wt"),
            source_page=page_number,
            is_ambiguous=gross_wt == 0.0,
            flag_reason="Gross weight missing on invoice" if gross_wt == 0.0 else None,
        )
        net_field = ExtractedField[float](
            value=net_wt,
            raw_text=net_match.group(0) if net_match else None,
            confidence=0.95 if net_wt > 0.0 else 0.30,
            source_page=page_number,
        )

        # 10. Freight Amount ("Add: Frieght" / "Add: Freight")
        # PRD §5.4: Amount 0 = party freight (dealer pays); amount above 0 = shipper pays
        # Handle both single-value ("Add: Frieght: 2642.00") and rate+extended-value ("Add: Frieght 1780.00  9072.00")
        frt_match = re.search(
            r"(?:add[:\s]*frie?ght|freight\s*charges?)[:\s]*([\d,]+(?:\.\d+)?)(?:[ \t]+([\d,]+(?:\.\d+)?))?",
            text,
            re.IGNORECASE,
        )
        frt_val = 0.0
        if frt_match:
            try:
                v_first = float(frt_match.group(1).replace(",", "").strip())
                v_second = float(frt_match.group(2).replace(",", "").strip()) if frt_match.group(2) else None
                frt_val = v_second if (v_second is not None and v_second >= 0.0) else v_first
            except (ValueError, TypeError):
                frt_val = 0.0
        frt_field = ExtractedField[float](
            value=frt_val,
            raw_text=frt_match.group(0) if frt_match else "0.0 (Party Freight)",
            confidence=0.95 if frt_match else 0.90,  # 0.0 is common and expected for party freight
            bounding_box=find_box(r"frie?ght"),
            source_page=page_number,
        )

        # 11. Net Claim Rs / Invoice Total
        claim_val = 0.0
        # Check standard invoice total / net claim headers (accounting for currency/glyph prefixes like INR, I, ₹, Rs., |)
        m_nc = re.search(
            r"(?:invoice\s*total|net\s*claim(?:\s*rs\.?)?|total\s*(?:invoice)?\s*(?:value|amount)|grand\s*total)[:\s]*[\r\n\s]*(?:inr|rs\.?|[iI|₹Rs\.])*\s*([\d,]+(?:\.\d+)?)",
            text,
            re.IGNORECASE,
        )
        if m_nc:
            try:
                candidate = float(m_nc.group(1).replace(",", ""))
                if candidate > 10.0:
                    claim_val = candidate
            except ValueError:
                pass

        if claim_val == 0.0:
            candidates = [
                float(x.replace(",", ""))
                for x in re.findall(r"(?:^|[\s₹iI|Rs\.])(\d{4,7}\.\d{2})\b", text)
            ]
            val_candidates = [
                x for x in candidates
                if x > 1000.0 and abs(x - gross_wt) > 1.0 and abs(x - net_wt) > 1.0
            ]
            if val_candidates:
                claim_val = val_candidates[-1]
            else:
                c2 = [float(x.replace(",", "")) for x in re.findall(r"\b(\d{5,7})\b", text)]
                val_c2 = [
                    x for x in c2
                    if x > 10000.0
                    and x not in (627001, 625001, 641001, 620001)
                    and (not lr_field or int(x) != int(lr_field.normalized_value))
                ]
                if val_c2:
                    claim_val = val_c2[-1]

        claim_field = ExtractedField[float](
            value=claim_val,
            raw_text=str(claim_val) if claim_val > 0.0 else None,
            confidence=0.95 if claim_val > 0.0 else 0.40,
            bounding_box=find_box(r"net\s*claim|taxable\s*value|total"),
            source_page=page_number,
            is_ambiguous=claim_val == 0.0,
            flag_reason="Net Claim Rs missing on invoice" if claim_val == 0.0 else None,
        )

        dyn_consignor, dyn_from = extract_consignor_and_from(text)

        return MaterialInvoiceData(
            invoice_number=inv_field,
            invoice_date=date_field,
            vehicle_number=veh_field,
            printed_lr_number=lr_field,
            eway_bill_number=ewb_field,
            bill_to_party=bill_to_field,
            ship_to_party=ship_to_field,
            packages_description=pkg_desc_field,
            package_count=pkg_count_field,
            net_weight_kg=net_field,
            gross_weight_kg=gross_field,
            freight_amount=frt_field,
            net_claim_rs=claim_field,
            consignor_name=dyn_consignor,
            from_place=dyn_from,
        )

    @staticmethod
    def _parse_date(text: str) -> Optional[str]:
        MONTH_MAP = {
            "jan": "01", "feb": "02", "mar": "03", "apr": "04", "may": "05", "jun": "06",
            "jul": "07", "aug": "08", "sep": "09", "oct": "10", "nov": "11", "dec": "12",
        }
        # e.g. 24-Oct-2026, 24 Oct 2026
        m_mon = re.search(
            r"(?:invoice\s*date|date)?[:\s]*[\r\n\s]*(\d{1,2})[-/\s]([A-Za-z]{3})[a-z]*[-/\s](\d{2,4})\b",
            text,
            re.IGNORECASE,
        )
        if m_mon:
            mth = MONTH_MAP.get(m_mon.group(2).lower()[:3])
            if mth:
                d = int(m_mon.group(1))
                y = m_mon.group(3)
                if len(y) == 2:
                    y = f"20{y}"
                return f"{d:02d}/{mth}/{y}"
        # e.g. 24/10/2026, 24-10-2026
        m_num = re.search(
            r"(?:date[:\s]*|\b)(\d{1,2})[-/\.](\d{1,2})[-/\.](\d{2,4})\b",
            text,
            re.IGNORECASE,
        )
        if m_num:
            d = int(m_num.group(1))
            m = int(m_num.group(2))
            y = m_num.group(3)
            if len(y) == 2:
                y = f"20{y}"
            return f"{d:02d}/{m:02d}/{y}"
        return None
