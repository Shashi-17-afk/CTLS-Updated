"""
TMS Excel Exporter for BeSpoke Logistics Extraction Engine.
Generates completed, formatted .xlsx workbooks strictly matching the client's
preferred unified booking format:
- Two worksheets: 'Group Booking' and 'Direct Booking'
- 27 columns for Erode; 30 columns for Tirunelveli (adds Net Weight (MT), Agreement No, PDF File before PDF Page)
- 3 blank separator rows between distinct trucks on both sheets.
"""

import io
from pathlib import Path
import re
from typing import Any, Optional
import openpyxl
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from backend.app.schemas.classification import BookingType, LoadingPoint
from backend.app.schemas.tms_booking import (
    FieldStatus,
    TMSReviewResponse,
    TMSTruckDossier,
)
from backend.app.services.grouping.range_expander import InvoiceRangeExpander
from backend.app.services.reconciliation.range_compressor import InvoiceRangeCompressor
from backend.app.services.tms.tms_mapper import (
    UNIFIED_ERODE_COLUMNS,
    UNIFIED_TIRUNELVELI_COLUMNS,
    format_dd_mm_yyyy,
    format_unloading_point,
    is_garbled_driver_name,
    normalize_and_validate_lr,
)

ERODE_HEADERS = [col[2] for col in UNIFIED_ERODE_COLUMNS]
TIRUNELVELI_HEADERS = [col[2] for col in UNIFIED_TIRUNELVELI_COLUMNS]

ERODE_COLUMN_WIDTHS: dict[int, float] = {
    1: 13.0,   # Booking Type
    2: 14.0,   # Truck No
    3: 11.0,   # LR No
    4: 13.0,   # LR Date
    5: 15.0,   # From
    6: 16.0,   # To
    7: 36.0,   # Consignor
    8: 34.0,   # Bill To / Party on LR
    9: 38.0,   # Unloading Points
    10: 22.0,  # Invoice Nos
    11: 13.0,  # Invoice Date
    12: 28.0,  # E-way Bill Nos
    13: 14.0,  # Bundles / Reels
    14: 16.0,  # Unit
    15: 13.0,  # Weight (MT)
    16: 14.0,  # Freight Amount
    17: 16.0,  # Despatch Frt Amt
    18: 18.0,  # Despatch Fright Code
    19: 18.0,  # Owner Name
    20: 18.0,  # Owner Address
    21: 14.0,  # Owner Phone
    22: 18.0,  # Driver Name
    23: 18.0,  # Driver Address
    24: 14.0,  # Driver Phone
    25: 14.0,  # DL No
    26: 46.0,  # Notes
    27: 11.0,  # PDF Page
}

TIRUNELVELI_COLUMN_WIDTHS: dict[int, float] = {
    **ERODE_COLUMN_WIDTHS,
    27: 15.0,  # Net Weight (MT)
    28: 14.0,  # Agreement No
    29: 14.0,  # PDF File
    30: 11.0,  # PDF Page
}


class TMSExcelExporter:
    """Exports completed booking dossiers into the client's preferred unified Excel format."""

    SEPARATOR_BLANK_ROWS = 3

    @classmethod
    def export(
        cls,
        review: TMSReviewResponse,
        template_path: Optional[Path] = None,
    ) -> bytes:
        """
        Generates the unified Excel workbook with 'Group Booking' and 'Direct Booking' sheets
        and 3 blank separator rows between distinct trucks.
        """
        use_tirunelveli_cols = cls._uses_tirunelveli_schema(review)
        headers = TIRUNELVELI_HEADERS if use_tirunelveli_cols else ERODE_HEADERS
        widths = TIRUNELVELI_COLUMN_WIDTHS if use_tirunelveli_cols else ERODE_COLUMN_WIDTHS

        wb = openpyxl.Workbook()
        ws_group = wb.active
        ws_group.title = "Group Booking"
        ws_direct = wb.create_sheet(title="Direct Booking")

        group_trucks = [t for t in review.trucks if cls._is_group_truck(t)]
        direct_trucks = [t for t in review.trucks if not cls._is_group_truck(t)]

        cls._populate_sheet(ws_group, group_trucks, "Group", headers, widths, use_tirunelveli_cols)
        cls._populate_sheet(ws_direct, direct_trucks, "Direct", headers, widths, use_tirunelveli_cols)

        output_stream = io.BytesIO()
        wb.save(output_stream)
        output_stream.seek(0)
        return output_stream.getvalue()

    @staticmethod
    def _uses_tirunelveli_schema(review: TMSReviewResponse) -> bool:
        if review.loading_point == LoadingPoint.TIRUNELVELI:
            return True
        for t in review.trucks:
            if t.loading_point == LoadingPoint.TIRUNELVELI:
                return True
            if t.trip_fields.get("agreement_no") and t.trip_fields["agreement_no"].value:
                return True
            if t.trip_fields.get("pdf_file") and t.trip_fields["pdf_file"].value:
                return True
            for c in t.consignments:
                if c.fields.get("net_weight_mt") and c.fields["net_weight_mt"].value:
                    return True
        return False

    @classmethod
    def _is_group_truck(cls, truck: TMSTruckDossier) -> bool:
        """Determines whether a truck belongs on Group Booking or Direct Booking sheet."""
        if truck.booking_type == BookingType.GROUP:
            return True
        if truck.booking_type == BookingType.DIRECT:
            return False
        return len(truck.consignments or []) > 1

    @staticmethod
    def _to_float(val: Any) -> Optional[float]:
        if val is None or val == "":
            return None
        if isinstance(val, (int, float)):
            return float(val)
        try:
            return float(str(val).replace(",", "").strip())
        except (ValueError, TypeError):
            return None

    @staticmethod
    def _to_int(val: Any) -> Optional[int]:
        if val is None or val == "":
            return None
        if isinstance(val, int):
            return val
        if isinstance(val, float):
            return int(val)
        try:
            return int(float(str(val).replace(",", "").strip()))
        except (ValueError, TypeError):
            return None

    @classmethod
    def _resolve_5digit_lr(
        cls,
        raw_lr: Optional[str],
        truck_number: Optional[str],
        truck_weight_mt: Optional[float],
        running_lr: Optional[int] = None,
        audit_notes: Optional[list[str]] = None,
        party_name: Optional[str] = None,
    ) -> tuple[str, bool, Optional[str], Optional[int]]:
        """Normalizes supported LR readings and preserves unresolved cases for review."""
        if audit_notes:
            for n in audit_notes:
                m_sug = re.search(r"suggested consecutive:\s*([1-9]\d{4})", str(n))
                if m_sug:
                    sug_val = m_sug.group(1)
                    return sug_val, True, "check LR number", int(sug_val)

        if not raw_lr or str(raw_lr).strip() in ("MISSING_LR", "CHECK LR", "UNKNOWN", "NONE"):
            return "CHECK LR", True, "check LR number", running_lr

        lr_clean, is_valid, _ = normalize_and_validate_lr(
            raw_lr,
            truck_number,
            truck_weight_mt,
        )
        if is_valid and lr_clean:
            return lr_clean, False, None, int(lr_clean)

        if raw_lr and re.fullmatch(r"(?:30|34|36|37)\d{2}", str(raw_lr).strip()):
            raw_s = str(raw_lr).strip()
            sug_val = f"{raw_s[:2]}0{raw_s[2:]}"
            return sug_val, True, "check LR number", int(sug_val)

        return lr_clean or "CHECK LR", True, "check LR number", running_lr

    @classmethod
    def _invoice_cells(cls, truck: TMSTruckDossier, consignments: list) -> tuple[str, str, str]:
        """Keep printed invoice records, dates and E-Way bills aligned in invoice order."""
        records: dict[str, str] = {}
        ewbs: list[str] = []
        for c in consignments:
            if c is None:
                continue
            local_records: dict[str, str] = {}
            local_ewbs: list[str] = []
            date_field = c.fields.get("invoice_date")
            explicit_inv_date = cls._get_field_val(truck, c, "invoice_date", "")

            for inv in c.invoice_records:
                if inv.invoice_no:
                    expansion = InvoiceRangeExpander.expand(inv.invoice_no)
                    numbers = expansion.expanded_numbers if not expansion.is_ambiguous else [inv.invoice_no]
                    date = inv.invoice_date or explicit_inv_date
                    if date_field and date_field.status == FieldStatus.USER_ENTERED:
                        date = date_field.value
                    for number in numbers:
                        local_records.setdefault(number, format_dd_mm_yyyy(date) or "")
                if inv.eway_bill:
                    local_ewbs.extend(x.strip() for x in inv.eway_bill.split(",") if x.strip())

            field = c.fields.get("invoice_no")
            if field and (not local_records or field.status == FieldStatus.USER_ENTERED):
                expanded = InvoiceRangeExpander.expand(str(field.value or ""))
                numbers = expanded.expanded_numbers if not expanded.is_ambiguous else [str(field.value or "")]
                local_records = {
                    n: local_records.get(n) or format_dd_mm_yyyy(explicit_inv_date) or ""
                    for n in numbers
                    if n
                }

            ewb_field = c.fields.get("eway_bill")
            if ewb_field and ewb_field.status == FieldStatus.USER_ENTERED:
                local_ewbs = []
            ewb = cls._get_field_val(truck, c, "eway_bill", "")
            if ewb:
                local_ewbs.extend(x.strip() for x in str(ewb).split(",") if x.strip())

            for number, date in local_records.items():
                records.setdefault(number, date)
            ewbs.extend(local_ewbs)

        numbers = sorted(records, key=lambda n: (len(n), n))
        dates = [records[n] for n in numbers if records[n]]
        if dates and len(set(dates)) == 1:
            date_cell = dates[0]
        elif dates:
            date_cell = ", ".join(dict.fromkeys(dates))
        else:
            date_cell = format_dd_mm_yyyy(cls._get_field_val(truck, consignments[0] if consignments else None, "invoice_date", "")) or ""
        clean_ewbs = [x for x in dict.fromkeys(ewbs) if re.fullmatch(r"\d{12}", str(x).strip())]
        return InvoiceRangeCompressor.compress(numbers), date_cell, ", ".join(clean_ewbs)

    @classmethod
    def _populate_sheet(
        cls,
        ws: openpyxl.worksheet.worksheet.Worksheet,
        trucks: list[TMSTruckDossier],
        booking_label: str,
        headers: list[str],
        widths: dict[int, float],
        use_tirunelveli_cols: bool,
    ) -> None:
        header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
        header_font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
        data_font = Font(name="Calibri", size=10)
        yellow_fill = PatternFill(start_color="FFFF99", end_color="FFFF99", fill_type="solid")
        thin_border = Border(
            left=Side(style="thin", color="D3D3D3"),
            right=Side(style="thin", color="D3D3D3"),
            top=Side(style="thin", color="D3D3D3"),
            bottom=Side(style="thin", color="D3D3D3"),
        )

        # Row 1: Unified Headers
        ws.row_dimensions[1].height = 26.0
        ws.freeze_panes = "A2"
        for col_idx, col_name in enumerate(headers, start=1):
            c = ws.cell(row=1, column=col_idx, value=col_name)
            c.fill = header_fill
            c.font = header_font
            c.border = thin_border
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            ws.column_dimensions[get_column_letter(col_idx)].width = widths.get(col_idx, max(len(col_name) + 4, 14))

        current_row = 2
        for t_idx, truck in enumerate(trucks):
            consignments = truck.consignments or [None]
            running_lr: Optional[int] = None

            lr_weights = [
                cls._to_float(cls._get_field_val(truck, c, "weight", None))
                for c in consignments
                if c is not None
            ]
            lr_weight_mismatch = bool(
                truck.total_gross_weight_mt
                and truck.total_gross_weight_mt > 0
                and lr_weights
                and all(w is not None and w > 0 for w in lr_weights)
                and abs(sum(lr_weights) - truck.total_gross_weight_mt) > 0.05
            )

            for c_idx, c_item in enumerate(consignments):
                is_dummy = c_item is None
                c_notes = list(dict.fromkeys(getattr(c_item, "audit_notes", []) or [])) if not is_dummy else []
                if lr_weight_mismatch and "LR weights do not add up" not in c_notes:
                    c_notes.append("LR weights do not add up")

                raw_lr = cls._get_field_val(
                    truck,
                    c_item,
                    "lr_number",
                    c_item.lr_number if c_item else "",
                )
                lr_val, has_check_lr, lr_note, running_lr = cls._resolve_5digit_lr(
                    raw_lr,
                    truck.truck_number,
                    truck.total_gross_weight_mt,
                    running_lr=running_lr,
                    audit_notes=c_notes,
                )
                if lr_note and lr_note not in c_notes:
                    c_notes.append(lr_note)

                inv_cell, inv_date_cell, eway_cell = cls._invoice_cells(truck, [c_item] if c_item else [])
                lr_date_val = format_dd_mm_yyyy(
                    cls._get_field_val(truck, c_item, "lr_date", "")
                    or cls._get_field_val(truck, None, "pickup_date", "")
                    or getattr(truck, "booking_date", "")
                ) or ""

                is_tir = truck.loading_point == LoadingPoint.TIRUNELVELI or use_tirunelveli_cols
                default_from = "Tirunelveli" if truck.loading_point == LoadingPoint.TIRUNELVELI else "Pallipalayam"
                default_consignor = (
                    "Seshasayee Paper and Boards Ltd, Tirunelveli"
                    if truck.loading_point == LoadingPoint.TIRUNELVELI
                    else "Seshasayee Paper and Boards Ltd, Erode"
                )

                from_val = cls._get_field_val(truck, c_item, "from_place", default_from)
                to_val = cls._get_field_val(truck, c_item, "to_place", "")
                consignor_val = cls._get_field_val(truck, c_item, "consignor", default_consignor)

                bill_to_val = cls._get_field_val(truck, c_item, "bill_to", cls._get_field_val(truck, c_item, "party_dropdown", ""))
                unload_val = cls._get_field_val(truck, c_item, "unloading_points", "")
                if not unload_val and bill_to_val:
                    unload_val = format_unloading_point(bill_to_val, to_val)

                packs_val = cls._to_int(cls._get_field_val(truck, c_item, "no_of_packs", None))
                if packs_val is None and booking_label == "Direct":
                    packs_val = cls._to_int(cls._get_field_val(truck, None, "no_of_packages", truck.total_packages or None))

                unit_val = cls._get_field_val(truck, c_item, "unit", "")
                if str(unit_val).upper() == "MT":
                    unit_val = "Bundles"

                wt_val = cls._to_float(cls._get_field_val(truck, c_item, "weight", None))
                if (wt_val is None or wt_val == 0.0) and booking_label == "Direct" and len(consignments) == 1:
                    wt_val = truck.total_gross_weight_mt if truck.total_gross_weight_mt > 0 else None

                lr_frt_val = cls._to_float(cls._get_field_val(truck, c_item, "lr_freight_amount", None))
                desp_frt_val = cls._to_float(cls._get_field_val(truck, c_item, "freight_charges", None))
                fright_code_val = cls._get_field_val(truck, c_item, "despatch_fright_code", "")

                raw_driver = cls._get_field_val(truck, None, "driver_name", "")
                driver_field = truck.trip_fields.get("driver_name")
                driver_needs_review = bool(
                    not raw_driver
                    or is_garbled_driver_name(raw_driver)
                    or (driver_field and driver_field.status == FieldStatus.NEEDS_REVIEW)
                )
                driver_val = "" if driver_needs_review else str(raw_driver).strip()

                owner_name_val = cls._get_field_val(truck, None, "owner_name", "")
                owner_addr_val = cls._get_field_val(truck, None, "owner_address", "")
                owner_phone_val = cls._get_field_val(truck, None, "owner_phone", "")
                driver_addr_val = cls._get_field_val(truck, None, "driver_address", "")
                driver_phone_val = cls._get_field_val(truck, None, "driver_phone", "")
                dl_no_val = cls._get_field_val(truck, None, "driver_license", "")
                pdf_page_val = cls._to_int(cls._get_field_val(truck, c_item, "pdf_page", c_item.source_page if c_item else None))

                if not unload_val and "check unloading points" not in c_notes:
                    c_notes.append("check unloading points")
                if not inv_date_cell and "check invoice date" not in c_notes:
                    c_notes.append("check invoice date")
                if not eway_cell and "check e-way bill" not in c_notes:
                    c_notes.append("check e-way bill")
                if driver_needs_review and "check driver name" not in c_notes:
                    c_notes.append("check driver name")

                notes_str = "; ".join(dict.fromkeys(str(n) for n in c_notes if n))

                row_map: dict[int, Any] = {
                    1: booking_label,
                    2: cls._get_field_val(truck, None, "license_plate", truck.truck_number),
                    3: lr_val,
                    4: lr_date_val,
                    5: from_val,
                    6: to_val,
                    7: consignor_val,
                    8: bill_to_val,
                    9: unload_val,
                    10: inv_cell,
                    11: inv_date_cell,
                    12: eway_cell,
                    13: packs_val if (packs_val is not None and packs_val > 0) else "",
                    14: unit_val,
                    15: wt_val if (wt_val is not None and wt_val > 0) else "",
                    16: lr_frt_val if lr_frt_val is not None else "",
                    17: desp_frt_val if desp_frt_val is not None else "",
                    18: str(fright_code_val) if fright_code_val not in (None, "") else "",
                    19: owner_name_val,
                    20: owner_addr_val,
                    21: owner_phone_val,
                    22: driver_val,
                    23: driver_addr_val,
                    24: driver_phone_val,
                    25: dl_no_val,
                    26: notes_str,
                }

                if use_tirunelveli_cols:
                    net_wt_val = cls._to_float(cls._get_field_val(truck, c_item, "net_weight_mt", None))
                    row_map[27] = net_wt_val if (net_wt_val is not None and net_wt_val > 0) else ""
                    row_map[28] = cls._get_field_val(truck, None, "agreement_no", "")
                    row_map[29] = cls._get_field_val(truck, None, "pdf_file", "")
                    row_map[30] = pdf_page_val if pdf_page_val is not None else ""
                else:
                    row_map[27] = pdf_page_val if pdf_page_val is not None else ""

                pdf_page_col = 30 if use_tirunelveli_cols else 27
                ws.row_dimensions[current_row].height = 22.0

                for col_idx in range(1, len(headers) + 1):
                    cell = ws.cell(row=current_row, column=col_idx)
                    val = row_map.get(col_idx)

                    if col_idx in (15,) or (use_tirunelveli_cols and col_idx == 27):
                        f_val = cls._to_float(val)
                        if f_val is not None and f_val > 0:
                            cell.value = round(f_val, 4)
                            cell.number_format = "0.####"
                        else:
                            cell.value = ""
                        cell.alignment = Alignment(horizontal="right", vertical="center")
                    elif col_idx in (13, pdf_page_col):
                        i_val = cls._to_int(val)
                        if i_val is not None and i_val > 0:
                            cell.value = i_val
                            cell.number_format = "#,##0"
                        else:
                            cell.value = ""
                        cell.alignment = Alignment(horizontal="right", vertical="center")
                    elif col_idx in (16, 17):
                        f_val = cls._to_float(val)
                        if f_val is not None:
                            cell.value = round(f_val, 2)
                            cell.number_format = "#,##0.##"
                        else:
                            cell.value = ""
                        cell.alignment = Alignment(horizontal="right", vertical="center")
                    elif col_idx in (3, 10, 12, 18, 21, 24, 25) or (use_tirunelveli_cols and col_idx == 28):
                        cell.value = str(val) if val not in (None, "") else ""
                        cell.number_format = "@"
                        if col_idx in (3, 18, 21, 24, 25, 28):
                            cell.alignment = Alignment(horizontal="center", vertical="center")
                        else:
                            cell.alignment = Alignment(vertical="center")
                    elif col_idx in (1, 2, 4, 11, 14):
                        cell.value = str(val) if val not in (None, "") else ""
                        cell.alignment = Alignment(horizontal="center", vertical="center")
                    elif col_idx == 26:
                        cell.value = str(val) if val not in (None, "") else ""
                        cell.alignment = Alignment(wrap_text=True, vertical="top")
                    else:
                        cell.value = val if val is not None else ""
                        cell.alignment = Alignment(vertical="center")

                    cell.font = data_font
                    cell.border = thin_border

                    # Visual review flags matching Operations Audit
                    if col_idx == 3 and has_check_lr:
                        cell.fill = yellow_fill
                        cell.comment = Comment("check LR number", "System")
                    elif col_idx == 9 and not unload_val:
                        cell.fill = yellow_fill
                        cell.comment = Comment("check unloading points", "System")
                    elif col_idx == 22 and driver_needs_review:
                        cell.fill = yellow_fill
                        cell.comment = Comment("check driver name", "System")
                    elif col_idx == 24 and not driver_phone_val:
                        cell.fill = yellow_fill
                        cell.comment = Comment("check driver phone", "System")

                current_row += 1

            # Client preferred format: 3 blank separator rows between distinct trucks
            if t_idx < len(trucks) - 1:
                for _ in range(cls.SEPARATOR_BLANK_ROWS):
                    ws.row_dimensions[current_row].height = 14.0
                    current_row += 1

    @staticmethod
    def _get_field_val(
        truck: TMSTruckDossier,
        consignment: Optional[Any],
        clean_id: str,
        default_val: Any = "",
    ) -> Any:
        """Retrieves field value from consignment or trip dictionary, sanitizing sentinels and falling back to default."""
        if consignment and hasattr(consignment, "fields"):
            field = consignment.fields.get(clean_id)
            if field and field.value is not None:
                val_str = str(field.value).strip()
                if val_str and val_str not in ("MISSING_LR", "UNKNOWN_DATE"):
                    return field.value

        trip_field = truck.trip_fields.get(clean_id)
        if trip_field and trip_field.value is not None:
            val_str = str(trip_field.value).strip()
            if val_str and val_str not in ("MISSING_LR", "UNKNOWN_DATE"):
                return trip_field.value

        if default_val in ("UNKNOWN_DATE", "MISSING_LR"):
            return ""
        return default_val
